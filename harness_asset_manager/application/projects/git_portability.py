"""Read-only Git preflight for a verified checkout's proposed regular files."""

from __future__ import annotations

import hashlib
import os
import selectors
import stat
import subprocess
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from time import monotonic

from harness_asset_manager.errors import MutationError

from .registry import open_directory

_MAX_TARGETS = 2048
_MAX_DEPTH = 16
_MAX_DIRECTORY_ENTRIES = 100_000
_MAX_OUTPUT = 16 * 1024 * 1024
_TIMEOUT = 8
_CONTROL_NAMES = {".git", "git~1", ".gitattributes", ".gitignore"}

# These are metadata queries. There is no command that reads candidate bytes,
# starts a filter, refreshes the index, walks a submodule, or stages anything.
_COMMANDS = {
    "root": ("rev-parse", "--show-prefix", "--is-inside-work-tree", "--path-format=absolute",
             "--git-path", "info/attributes"),
    "index": ("ls-files", "--full-name", "--stage", "-v", "-z"),
    "ignore": ("check-ignore", "--no-index", "--stdin", "-z"),
    "attributes": ("check-attr", "--all", "--stdin", "-z"),
    "indexed_attributes": ("check-attr", "--cached", "--all", "--stdin", "-z"),
    "autocrlf": ("config", "--null", "--type=bool-or-str", "--get", "core.autocrlf"),
    "filemode": ("config", "--null", "--type=bool", "--get", "core.filemode"),
    "sparse": ("config", "--null", "--type=bool", "--get", "core.sparsecheckout"),
    "head": ("rev-parse", "--verify", "--quiet", "HEAD"),
    "branch": ("symbolic-ref", "--quiet", "HEAD"),
}


@dataclass(frozen=True)
class GitCandidate:
    """A canonical checkout-relative file and the bytes and execute bit to publish."""

    path: PurePosixPath
    content: bytes
    executable: bool = False


def _refused(reason: str, *, conflict: bool = False) -> MutationError:
    return MutationError(
        f"Git portability check failed. {reason}",
        409 if conflict else 422,
        code="git_not_portable",
    )


def _query(root: Path, name: str, deadline: float, payload: bytes | None = None) -> bytes:
    # Keep the installation's actual config for worktree queries. Clear inherited
    # Git controls, tracing and helper environments, including GIT_CONFIG_COUNT,
    # GIT_INDEX_FILE and GIT_ATTR_SOURCE.
    env = {key: os.environ[key] for key in ("PATH", "HOME", "XDG_CONFIG_HOME") if key in os.environ}
    env.update(
        GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
        GIT_TERMINAL_PROMPT="0",
    )
    command = ["git", "--no-pager", "-C", str(root), "-c", "core.fsmonitor=false",
               "-c", "core.untrackedCache=false"]
    if name == "indexed_attributes":
        # Inspect versioned rules for the clone, independently of this user's
        # global and system attributes. The caller also excludes info/attributes.
        env["GIT_ATTR_NOSYSTEM"] = "1"
        command.extend(("-c", f"core.attributesFile={os.devnull}"))
    command.extend(_COMMANDS[name])
    try:
        with subprocess.Popen(
            command, env=env, stdin=subprocess.PIPE if payload else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as process, selectors.DefaultSelector() as streams:
            assert process.stdout is not None and process.stderr is not None
            streams.register(process.stdout, selectors.EVENT_READ)
            streams.register(process.stderr, selectors.EVENT_READ)
            remaining = memoryview(payload or b"")
            if payload:
                assert process.stdin is not None
                os.set_blocking(process.stdin.fileno(), False)
                streams.register(process.stdin, selectors.EVENT_WRITE)
            output = bytearray()
            try:
                while streams.get_map():
                    ready = streams.select(max(0, deadline - monotonic()))
                    if not ready or monotonic() >= deadline:
                        raise TimeoutError
                    for key, event in ready:
                        if event == selectors.EVENT_WRITE:
                            remaining = remaining[os.write(key.fd, remaining[:65536]):]
                            if not remaining:
                                streams.unregister(key.fd)
                                assert process.stdin is not None
                                process.stdin.close()
                            continue
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            streams.unregister(key.fd)
                        elif key.fd == process.stderr.fileno():
                            # Git can return success after ignoring unreadable rules.
                            raise ValueError
                        else:
                            output.extend(chunk)
                            if len(output) > _MAX_OUTPUT:
                                raise ValueError
                code = process.wait(timeout=max(0, deadline - monotonic()))
                allowed = (0, 1) if name in {"ignore", "autocrlf", "filemode", "sparse", "head", "branch"} else (0,)
                if code not in allowed:
                    raise ValueError
                return bytes(output)
            finally:
                if process.poll() is None:
                    process.kill()
    except (OSError, subprocess.SubprocessError, ValueError):
        raise _refused("Checkout metadata could not be read within the preflight limits.") from None


def _key(name: str) -> str:
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def _targets(
    candidates: Iterable[GitCandidate],
) -> tuple[dict[bytes, GitCandidate], dict[tuple[str, ...], tuple[str, ...]]]:
    files: dict[bytes, GitCandidate] = {}
    spellings: dict[tuple[str, ...], tuple[str, ...]] = {}
    for candidate in candidates:
        path = candidate.path
        parts = path.parts
        try:
            name = path.as_posix().encode("utf-8")
            valid = (
                not path.is_absolute() and 0 < len(parts) <= _MAX_DEPTH
                and all(
                    part != ".." and _key(part) not in _CONTROL_NAMES
                    and not part.endswith((" ", "."))
                    and not any(
                        char in '\\:*?"<>|' or unicodedata.category(char) in {"Cc", "Cf", "Cs"}
                        for char in part
                    )
                    and len(part.encode("utf-8")) <= 255
                    for part in parts
                )
            )
        except UnicodeError:
            valid = False
        if not valid or len(files) >= _MAX_TARGETS:
            raise _refused("Expected a bounded set of checkout-relative file paths.")
        if not unicodedata.is_normalized("NFC", path.as_posix()):
            raise _refused("A destination name is outside Unicode NFC and Git may change its spelling.")
        if name in files:
            raise _refused("Destination file paths must be distinct.")
        files[name] = candidate
        key = tuple(map(_key, parts))
        for end in range(1, len(parts) + 1):
            if spellings.setdefault(key[:end], parts[:end]) != parts[:end]:
                raise _refused("Destination paths have a case or Unicode collision.", conflict=True)
    for candidate in files.values():
        if any(os.fsencode(parent.as_posix()) in files for parent in candidate.path.parents):
            raise _refused("A destination file overlaps another destination path.", conflict=True)
    return files, spellings


def _check_worktree(
    root: Path, spellings: dict[tuple[str, ...], tuple[str, ...]], deadline: float,
) -> None:
    children: dict[tuple[str, ...], dict[str, str]] = {}
    for key, parts in spellings.items():
        children.setdefault(key[:-1], {})[key[-1]] = parts[-1]
    entries = 0

    def inspect(fd: int, parent: tuple[str, ...], device: int) -> None:
        nonlocal entries
        expected = children[parent]
        with os.scandir(fd) as directory:
            for entry in directory:
                entries += 1
                if entries > _MAX_DIRECTORY_ENTRIES or monotonic() >= deadline:
                    raise TimeoutError
                key = _key(entry.name)
                if parent and key == ".git":
                    raise _refused("A destination crosses a nested checkout boundary.", conflict=True)
                if key not in expected:
                    continue
                if expected[key] != entry.name:
                    raise _refused("A destination collides with a worktree path by case or Unicode.", conflict=True)
                path = (*parent, key)
                if path in children:
                    child = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    try:
                        if os.fstat(child).st_dev != device:
                            raise OSError
                        inspect(child, path, device)
                    finally:
                        os.close(child)
                elif not entry.is_file(follow_symlinks=False):
                    raise _refused("A destination is occupied by a non-regular file.", conflict=True)

    try:
        with open_directory(root) as fd:
            inspect(fd, (), os.fstat(fd).st_dev)
    except OSError:
        raise _refused("Destination directories could not be inspected safely.") from None


def _check_index(
    output: bytes, files: dict[bytes, GitCandidate], spellings: dict[tuple[str, ...], tuple[str, ...]],
    replaced_asset: PurePosixPath | None = None,
) -> dict[bytes, bytes]:
    tracked: dict[bytes, bytes] = {}
    asset_key = tuple(map(_key, replaced_asset.parts)) if replaced_asset is not None else ()
    for record in output.split(b"\0"):
        if not record:
            continue
        metadata, separator, name = record.partition(b"\t")
        fields = metadata.split()
        if not separator or len(fields) != 4:
            raise _refused("Unexpected Git index metadata.")
        flag, mode, _, stage = fields
        parts = tuple(os.fsdecode(name).split("/"))
        if asset_key and tuple(map(_key, parts[:len(asset_key)])) == asset_key and (
            stage != b"0" or flag != b"H" or mode not in {b"100644", b"100755"}
        ):
            raise _refused("The asset overlaps a non-regular or unmerged Git index entry.", conflict=True)
        key: tuple[str, ...] = ()
        for end, part in enumerate(parts, 1):
            key += (_key(part),)
            spelling = spellings.get(key)
            if spelling is None:
                break
            if spelling != parts[:end]:
                raise _refused("A destination collides with an indexed path by case or Unicode.", conflict=True)
            if end < len(parts) and os.fsencode("/".join(spelling)) in files:
                raise _refused("A destination file overlaps an indexed directory.", conflict=True)
        else:
            if stage != b"0":
                raise _refused("A destination overlaps an unmerged Git index entry.", conflict=True)
            if mode == b"160000":
                raise _refused("A destination overlaps a Git submodule.", conflict=True)
            if flag != b"H" or mode not in {b"100644", b"100755"} or name not in files:
                raise _refused("A destination overlaps an unsupported Git index entry.", conflict=True)
            tracked[name] = mode
    return tracked


def _attributes(
    output: bytes, files: dict[bytes, GitCandidate], *, autocrlf: bool,
) -> None:
    records = output.split(b"\0")
    if records.pop() != b"" or len(records) % 3:
        raise _refused("Unexpected Git attribute metadata.")
    attributes: dict[bytes, dict[bytes, bytes]] = {}
    for name, attribute, value in zip(records[::3], records[1::3], records[2::3]):
        if name not in files:
            raise _refused("Unexpected Git attribute path.")
        attributes.setdefault(name, {})[attribute] = value
    for name, file in files.items():
        rules = attributes.get(name, {})
        # --all emits literal values such as filter=unset as well as -filter.
        # Their printed values are indistinguishable. Refuse both forms.
        if b"filter" in rules or b"working-tree-encoding" in rules or rules.get(b"ident") == b"set":
            raise _refused("A destination has unsupported Git filter, encoding, or ident attributes.")
        text = rules.get(b"text")
        legacy = rules.get(b"crlf")
        eol = rules.get(b"eol")
        # Explicit LF is stable in a fresh clone even with core.autocrlf=true.
        # A CR-free payload is conservative for both explicit and automatic text.
        if eol == b"lf" and b"\r" not in file.content:
            continue
        # Git reports -text and text=unset identically. Treat both as potentially
        # falling back to config, which is safe only without any normalization.
        if eol is not None or text in {b"set", b"auto"} or legacy not in {None, b"unset"} or autocrlf:
            raise _refused("A destination may undergo Git line-ending conversion.")


def validate_git_portability(root: Path, candidates: Iterable[GitCandidate]) -> None:
    """Raise MutationError unless exact candidate bytes and Git modes can round-trip.

    Call during preview and again before apply, with the registered, verified
    checkout root and every file that will be written, including package members,
    preferences and the lockfile. The caller owns checkout identity, publication
    and race protection. This check is a point-in-time inspection of Git state.
    Explicit versioned eol=lf supports CR-free payloads across checkout settings.
    Ordinary files without conversion rules assume a clone with default settings.
    """
    _inspect_git(root, candidates, replaced_asset=None, fingerprint=False)


def git_portability_fingerprint(
    root: Path, replaced_asset: PurePosixPath, candidates: Iterable[GitCandidate],
) -> str:
    """Validate the whole replacement tree and bind a preview to its Git state."""
    return _inspect_git(root, candidates, replaced_asset=replaced_asset, fingerprint=True)


def _inspect_git(
    root: Path, candidates: Iterable[GitCandidate], *,
    replaced_asset: PurePosixPath | None, fingerprint: bool,
) -> str:
    files, spellings = _targets(candidates)
    if not files:
        return ""
    deadline = monotonic() + _TIMEOUT
    readings: dict[str, bytes] = {}

    def inspect(name: str, payload: bytes | None = None) -> bytes:
        reading = _query(root, name, deadline, payload)
        readings[name] = reading
        return reading

    metadata = inspect("root")
    prefix = b"\ntrue\n"
    info_attrs = Path(os.fsdecode(metadata.removeprefix(prefix).removesuffix(b"\n")))
    if not root.is_absolute() or not metadata.startswith(prefix) or not info_attrs.is_absolute():
        raise _refused("Expected the root of a Git checkout.")

    if fingerprint:
        inspect("head")
        inspect("branch")
    tracked = _check_index(inspect("index"), files, spellings, replaced_asset)
    _check_worktree(root, spellings, deadline)
    untracked = b"".join(b"./" + name + b"\0" for name in files if name not in tracked)
    if untracked and inspect("ignore", untracked):
        raise _refused("A destination is untracked and ignored by Git.", conflict=True)
    if inspect("sparse") == b"true\0":
        raise _refused("Sparse checkouts are unsupported.")
    if inspect("filemode") == b"false\0":
        for name, file in files.items():
            if file.executable != (tracked.get(name) == b"100755"):
                raise _refused("Git core.filemode=false prevents recording a destination's execute bit.")

    paths = b"\0".join(files) + b"\0"
    autocrlf = inspect("autocrlf") not in {b"", b"false\0"}
    _attributes(inspect("attributes", paths), files, autocrlf=autocrlf)
    try:
        info = info_attrs.lstat()
    except FileNotFoundError:
        pass
    except OSError:
        raise _refused("Checkout-local Git attributes could not be verified.") from None
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_size:
            raise _refused("Checkout-local Git attributes can mask versioned rules on clone.")
    _attributes(inspect("indexed_attributes", paths), files, autocrlf=autocrlf)
    if not fingerprint:
        return ""
    for name in ("head", "branch", "index"):
        if _query(root, name, deadline) != readings[name]:
            raise MutationError("Git state changed during the portability check.", 409, code="stale_preview")
    digest = hashlib.sha256()
    for name, reading in sorted(readings.items()):
        digest.update(name.encode("ascii"))
        digest.update(b"\0")
        digest.update(len(reading).to_bytes(8, "big"))
        digest.update(reading)
    return digest.hexdigest()
