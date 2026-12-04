"""Self-update support across standalone, Homebrew, npm, and source installs."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

from harness_asset_manager import __version__
from harness_asset_manager.api.guards import is_loopback_host
from harness_asset_manager.application.marketplace_http import (
    configured_marketplace_ca_file,
)
from harness_asset_manager.application.projects.write_settings import (
    ProjectWriteOptions,
)
from harness_asset_manager.env_names import (
    RELEASE_BASE_URL_ENV,
    UPDATE_API_URL_ENV,
    UPDATE_REPO_ENV,
    env_get,
)

from .process import is_owned_runtime_process, terminate_process
from .state import (
    MANAGED_PROJECT_WRITES_ENV,
    RuntimeState,
    clear_runtime_state,
    load_runtime_state,
)

DEFAULT_UPDATE_REPO = "execsumo/harness-asset-manager"
BIN_SYMLINK_NAMES: tuple[str, ...] = ("ham", "harnessam", "harness-asset-manager")

InstallChannel = Literal["standalone", "homebrew", "npm", "source"]

_SEMVER_RE = re.compile(
    r"^(?P<major>0|[1-9][0-9]*)\.(?P<minor>0|[1-9][0-9]*)\.(?P<patch>0|[1-9][0-9]*)"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_EXTRACT_CHUNK_BYTES = 64 * 1024


class UpdateError(RuntimeError):
    """User-facing failure while checking for or applying an application update."""


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    tag: str
    target: str
    artifact_name: str
    artifact_url: str
    checksum_url: str


@dataclass(frozen=True)
class UpdateResult:
    channel: InstallChannel
    current_version: str
    target_version: str
    updated: bool
    up_to_date: bool
    check_only: bool
    message: str
    install_dir: str | None = None
    bin_dir: str | None = None
    symlinks: tuple[str, ...] = ()
    restarted: bool = False
    command: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "channel": self.channel,
            "currentVersion": self.current_version,
            "targetVersion": self.target_version,
            "updated": self.updated,
            "upToDate": self.up_to_date,
            "checkOnly": self.check_only,
            "message": self.message,
            "installDir": self.install_dir,
            "binDir": self.bin_dir,
            "symlinks": list(self.symlinks),
            "restarted": self.restarted,
            "command": self.command,
        }


def resolve_release_target(
    system: str | None = None,
    machine: str | None = None,
) -> str:
    """Map current OS and architecture to the release asset target slug."""
    active_system = (system or platform.system()).strip().lower()
    active_machine = (machine or platform.machine()).strip().lower()
    if active_system == "darwin":
        if active_machine in {"arm64", "aarch64"}:
            return "darwin-arm64"
        if active_machine in {"x86_64", "amd64"}:
            return "darwin-x64"
    elif active_system == "linux":
        if active_machine in {"x86_64", "amd64"}:
            return "linux-x64"
        if active_machine in {"arm64", "aarch64"}:
            return "linux-arm64"
    raise UpdateError(
        f"no prebuilt release artifact for platform={active_system} architecture={active_machine}"
    )


def normalize_version(raw: str) -> str:
    """Strip an optional leading ``v`` and validate strict ``MAJOR.MINOR.PATCH[-pre]`` syntax."""
    text = raw.strip()
    if text.startswith(("v", "V")):
        text = text[1:]
    match = _SEMVER_RE.fullmatch(text)
    if not match:
        raise UpdateError(f"invalid version string: {raw!r}")
    pre = match.group("pre")
    if pre is not None and any(part == "" for part in pre.split(".")):
        raise UpdateError(f"invalid prerelease version string: {raw!r}")
    # Drop optional build metadata if present so tags/paths stay canonical.
    base = f"{match.group('major')}.{match.group('minor')}.{match.group('patch')}"
    return f"{base}-{pre}" if pre is not None else base


def parse_semver(raw: str) -> tuple[int, int, int, int, tuple[tuple[int, int | str], ...]]:
    """Parse a semantic version into a comparable tuple (final release > prerelease)."""
    normalized = normalize_version(raw)
    match = _SEMVER_RE.fullmatch(normalized)
    assert match is not None
    major = int(match.group("major"))
    minor = int(match.group("minor"))
    patch = int(match.group("patch"))
    pre = match.group("pre")
    if pre is None:
        return (major, minor, patch, 1, ())
    pre_parts: list[tuple[int, int | str]] = []
    for part in pre.split("."):
        if part.isdigit():
            pre_parts.append((0, int(part)))
        else:
            pre_parts.append((1, part))
    return (major, minor, patch, 0, tuple(pre_parts))


def detect_install_channel(
    *,
    frozen: bool | None = None,
    executable: Path | str | None = None,
    env: dict[str, str] | None = None,
) -> InstallChannel:
    """Identify how this CLI was installed."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if not is_frozen:
        return "source"

    exe_path = Path(executable if executable is not None else sys.executable)
    candidates = [exe_path]
    try:
        resolved = exe_path.resolve(strict=False)
        if resolved != exe_path:
            candidates.append(resolved)
    except OSError:
        pass

    active_env = os.environ if env is None else env
    brew_prefix = (active_env.get("HOMEBREW_PREFIX") or "").strip()

    for candidate in candidates:
        parts = candidate.parts
        if "node_modules" in parts and "vendor" in parts:
            return "npm"
        for idx in range(len(parts) - 1):
            if parts[idx] == "Cellar" and parts[idx + 1] == "harness-asset-manager":
                return "homebrew"
            if parts[idx] == "opt" and parts[idx + 1] == "harness-asset-manager":
                return "homebrew"
        if brew_prefix:
            prefix_path = Path(brew_prefix)
            if (
                _is_relative_to(candidate, prefix_path / "Cellar" / "harness-asset-manager")
                or _is_relative_to(candidate, prefix_path / "opt" / "harness-asset-manager")
            ):
                return "homebrew"
    return "standalone"


def resolve_standalone_paths(
    *,
    executable: Path | str | None = None,
    argv0: str | None = None,
    home: Path | None = None,
    install_dir: str | Path | None = None,
    bin_dir: str | Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[Path, Path]:
    """Return ``(install_root, bin_dir)`` for a standalone binary install."""
    active_home = home if home is not None else Path.home()
    exe = Path(executable if executable is not None else sys.executable)

    if install_dir is not None:
        install_root = Path(os.path.expanduser(str(install_dir)))
    elif exe.parent.parent.name == "harness-asset-manager":
        install_root = exe.parent.parent
    else:
        install_root = active_home / ".local" / "lib" / "harness-asset-manager"

    if bin_dir is not None:
        resolved_bin_dir = Path(os.path.expanduser(str(bin_dir)))
    else:
        resolved_bin_dir = _detect_invocation_bin_dir(
            argv0=argv0,
            executable=exe,
            env=env,
        ) or (active_home / ".local" / "bin")

    return install_root, resolved_bin_dir


def _detect_invocation_bin_dir(
    *,
    argv0: str | None,
    executable: Path,
    env: dict[str, str] | None,
) -> Path | None:
    if not argv0:
        return None
    raw = argv0.strip()
    if not raw:
        return None
    if os.sep in raw or (os.altsep and os.altsep in raw):
        candidate = Path(os.path.expanduser(raw))
    else:
        active_path = (os.environ if env is None else env).get("PATH")
        located = shutil.which(raw, path=active_path)
        if not located:
            return None
        candidate = Path(located)
    try:
        if (
            candidate.is_symlink()
            and candidate.resolve(strict=False) == executable.resolve(strict=False)
            and candidate.parent.is_dir()
        ):
            return candidate.parent
    except OSError:
        return None
    return None


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _ssl_context(env: dict[str, str]) -> ssl.SSLContext | None:
    cafile = configured_marketplace_ca_file(env)
    if cafile is None:
        return None
    return ssl.create_default_context(cafile=str(cafile))


def _release_base_url(version: str, *, env: dict[str, str], repo: str) -> str:
    override = (env_get(env, RELEASE_BASE_URL_ENV) or "").strip()
    if override:
        return override.rstrip("/")
    return f"https://github.com/{repo}/releases/download/v{version}"


def _http_headers(env: dict[str, str], *, accept: str | None = None) -> dict[str, str]:
    headers = {"User-Agent": f"harness-asset-manager/{__version__}"}
    if accept:
        headers["Accept"] = accept
    token = (env.get("GITHUB_TOKEN") or env.get("GH_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _urlopen_bytes(
    url: str,
    *,
    env: dict[str, str],
    accept: str | None = None,
    timeout: float = 30.0,
) -> bytes:
    request = Request(url, headers=_http_headers(env, accept=accept))
    context = _ssl_context(env) if url.lower().startswith("https://") else None
    try:
        with urlopen(request, timeout=timeout, context=context) as response:
            return response.read()
    except HTTPError as error:
        raise UpdateError(f"failed to fetch {url}: HTTP {error.code}") from error
    except (URLError, TimeoutError, OSError) as error:
        raise UpdateError(f"failed to reach {url}: {error}") from error


def _download_to_file(
    url: str,
    destination: Path,
    *,
    env: dict[str, str],
    timeout: float = 120.0,
) -> None:
    request = Request(url, headers=_http_headers(env))
    context = _ssl_context(env) if url.lower().startswith("https://") else None
    try:
        with urlopen(request, timeout=timeout, context=context) as response:
            with destination.open("wb") as handle:
                shutil.copyfileobj(response, handle, length=_SAFE_EXTRACT_CHUNK_BYTES)
    except HTTPError as error:
        raise UpdateError(f"failed to download {url}: HTTP {error.code}") from error
    except (URLError, TimeoutError, OSError) as error:
        raise UpdateError(f"failed to download {url}: {error}") from error


def fetch_latest_release(
    *,
    env: dict[str, str],
    target: str,
    repo: str | None = None,
    timeout: float = 30.0,
) -> ReleaseInfo:
    """Query the latest GitHub Release and resolve artifact + checksum URLs."""
    active_repo = (repo or env_get(env, UPDATE_REPO_ENV) or DEFAULT_UPDATE_REPO).strip()
    api_url = (
        env_get(env, UPDATE_API_URL_ENV)
        or f"https://api.github.com/repos/{active_repo}/releases/latest"
    ).strip()

    raw_bytes = _urlopen_bytes(
        api_url,
        env=env,
        accept="application/vnd.github+json",
        timeout=timeout,
    )
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise UpdateError(f"invalid release metadata from {api_url}: {error}") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("tag_name"), str):
        raise UpdateError(f"release metadata missing tag_name from {api_url}")

    version = normalize_version(payload["tag_name"])
    tag = f"v{version}"
    artifact = f"harness-asset-manager-{tag}-{target}.tar.gz"
    checksum_asset = f"{artifact}.sha256"

    asset_urls: dict[str, str] = {}
    assets = payload.get("assets")
    if isinstance(assets, list):
        for item in assets:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            dl_url = item.get("browser_download_url")
            if isinstance(name, str) and isinstance(dl_url, str) and dl_url.strip():
                asset_urls[name] = dl_url.strip()

    release_base_override = (env_get(env, RELEASE_BASE_URL_ENV) or "").strip()
    if release_base_override:
        release_base = release_base_override.rstrip("/")
        artifact_url = f"{release_base}/{artifact}"
        checksum_url = f"{artifact_url}.sha256"
    else:
        release_base = _release_base_url(version, env=env, repo=active_repo)
        artifact_url = asset_urls.get(artifact) or f"{release_base}/{artifact}"
        checksum_url = asset_urls.get(checksum_asset) or f"{artifact_url}.sha256"

    return ReleaseInfo(
        version=version,
        tag=tag,
        target=target,
        artifact_name=artifact,
        artifact_url=artifact_url,
        checksum_url=checksum_url,
    )


def resolve_release_for_version(
    version: str,
    *,
    env: dict[str, str],
    target: str,
    repo: str | None = None,
) -> ReleaseInfo:
    """Resolve artifact + checksum URLs for an explicit version pin."""
    active_repo = (repo or env_get(env, UPDATE_REPO_ENV) or DEFAULT_UPDATE_REPO).strip()
    normalized = normalize_version(version)
    tag = f"v{normalized}"
    artifact = f"harness-asset-manager-{tag}-{target}.tar.gz"
    release_base = _release_base_url(normalized, env=env, repo=active_repo)
    return ReleaseInfo(
        version=normalized,
        tag=tag,
        target=target,
        artifact_name=artifact,
        artifact_url=f"{release_base}/{artifact}",
        checksum_url=f"{release_base}/{artifact}.sha256",
    )


def _verify_sha256(tarball_path: Path, checksum_text: str) -> None:
    tokens = checksum_text.strip().split()
    if not tokens:
        raise UpdateError(f"empty checksum payload for {tarball_path.name}")
    expected = tokens[0].lower()
    if not _SHA256_RE.fullmatch(expected):
        raise UpdateError(f"malformed SHA-256 digest for {tarball_path.name}")

    digest = hashlib.sha256()
    with tarball_path.open("rb") as handle:
        while True:
            chunk = handle.read(_SAFE_EXTRACT_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    actual = digest.hexdigest().lower()
    if actual != expected:
        raise UpdateError(
            f"checksum mismatch for {tarball_path.name}: expected {expected}, got {actual}"
        )


def _safe_extract_tar_gz(tarball_path: Path, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()

    try:
        with tarfile.open(tarball_path, "r:gz") as archive:
            members = archive.getmembers()
            validated: list[tuple[tarfile.TarInfo, Path, Path | None]] = []
            for member in members:
                if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
                    raise UpdateError(f"archive contains unsupported special file: {member.name}")
                out_path = _validated_member_path(member.name, dest_resolved=dest_resolved)
                link_target: Path | None = None
                if member.issym():
                    link_target = _validated_symlink_target(
                        member.linkname,
                        member_path=out_path,
                        dest_resolved=dest_resolved,
                    )
                elif member.islnk():
                    link_target = _validated_member_path(
                        member.linkname,
                        dest_resolved=dest_resolved,
                    )
                elif not (member.isdir() or member.isfile()):
                    raise UpdateError(f"archive contains unsupported entry type: {member.name}")
                validated.append((member, out_path, link_target))

            for member, out_path, link_target in validated:
                if member.isdir():
                    out_path.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    src_file = archive.extractfile(member)
                    if src_file is None:
                        raise UpdateError(f"unable to read archive entry: {member.name}")
                    with src_file, out_path.open("wb") as dst_file:
                        shutil.copyfileobj(src_file, dst_file, length=_SAFE_EXTRACT_CHUNK_BYTES)
                    mode = member.mode & 0o777
                    out_path.chmod(mode if mode else 0o644)
                elif member.issym():
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    if out_path.exists() or out_path.is_symlink():
                        out_path.unlink()
                    os.symlink(member.linkname, out_path)
                elif member.islnk():
                    assert link_target is not None
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    if out_path.exists() or out_path.is_symlink():
                        out_path.unlink()
                    os.link(link_target, out_path)
    except UpdateError:
        raise
    except (tarfile.TarError, OSError, EOFError) as error:
        raise UpdateError(f"failed to extract {tarball_path.name}: {error}") from error

    bundle_subdir = dest_dir / "harness-asset-manager"
    return bundle_subdir if bundle_subdir.is_dir() else dest_dir


def _validated_member_path(raw_name: str, *, dest_resolved: Path) -> Path:
    if not raw_name or "\0" in raw_name or "\\" in raw_name:
        raise UpdateError(f"invalid path in archive: {raw_name!r}")
    posix = PurePosixPath(raw_name)
    if posix.is_absolute():
        raise UpdateError(f"archive entry has absolute path: {raw_name}")
    parts = [part for part in posix.parts if part not in {"", "."}]
    if ".." in parts:
        raise UpdateError(f"archive entry escapes destination: {raw_name}")
    if not parts:
        return dest_resolved
    joined = dest_resolved.joinpath(*parts)
    if not _is_relative_to(joined, dest_resolved):
        raise UpdateError(f"archive entry escapes destination: {raw_name}")
    return joined


def _validated_symlink_target(
    raw_link: str,
    *,
    member_path: Path,
    dest_resolved: Path,
) -> Path:
    if not raw_link or "\0" in raw_link or "\\" in raw_link:
        raise UpdateError(f"invalid symlink target in archive: {raw_link!r}")
    posix_link = PurePosixPath(raw_link)
    if posix_link.is_absolute():
        raise UpdateError(f"archive symlink points outside destination: {raw_link}")
    resolved_target = Path(os.path.normpath(str(member_path.parent / raw_link)))
    if not _is_relative_to(resolved_target, dest_resolved):
        raise UpdateError(f"archive symlink escapes destination: {raw_link}")
    return resolved_target


def _smoke_check_binary(binary_path: Path, expected_version: str) -> None:
    if not binary_path.is_file():
        raise UpdateError(f"extracted bundle is missing executable: {binary_path}")
    binary_path.chmod(binary_path.stat().st_mode | 0o111)
    try:
        proc = subprocess.run(
            [str(binary_path), "--version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=30.0,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise UpdateError(f"new binary failed verification check: {error}") from error

    expected_output = f"harness-asset-manager {expected_version}"
    actual_output = proc.stdout.strip()
    if proc.returncode != 0 or actual_output != expected_output:
        detail = (proc.stderr or actual_output or f"exit {proc.returncode}").strip()
        raise UpdateError(
            f"new binary failed --version smoke check (expected {expected_output!r}, got {detail!r})"
        )


def _atomic_symlink(link_path: Path, target_path: Path) -> None:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_link = link_path.parent / f".{link_path.name}.update-{uuid4().hex}"
    os.symlink(str(target_path), str(tmp_link))
    try:
        os.replace(tmp_link, link_path)
    except BaseException:
        tmp_link.unlink(missing_ok=True)
        raise


def _install_bundle_atomic(staging_bundle: Path, final_version_dir: Path) -> None:
    install_root = final_version_dir.parent
    backup_dir: Path | None = None
    if final_version_dir.exists() or final_version_dir.is_symlink():
        backup_dir = install_root / f".backup-{final_version_dir.name}-{uuid4().hex}"
        shutil.move(str(final_version_dir), str(backup_dir))
    try:
        shutil.move(str(staging_bundle), str(final_version_dir))
    except BaseException:
        if backup_dir is not None and backup_dir.exists() and not final_version_dir.exists():
            shutil.move(str(backup_dir), str(final_version_dir))
        raise
    if backup_dir is not None and backup_dir.exists():
        shutil.rmtree(backup_dir, ignore_errors=True)


def _prune_old_versions(install_root: Path, *, keep_dirs: set[Path], max_keep: int = 2) -> None:
    if not install_root.is_dir():
        return
    resolved_keep: set[Path] = set()
    for path in keep_dirs:
        try:
            resolved_keep.add(path.resolve(strict=False))
        except OSError:
            resolved_keep.add(path)

    version_entries: list[tuple[tuple[int, int, int, int, tuple[tuple[int, int | str], ...]], Path]] = []
    for entry in install_root.iterdir():
        if not entry.is_dir() or entry.is_symlink() or not entry.name.startswith("v"):
            continue
        try:
            parsed = parse_semver(entry.name)
        except UpdateError:
            continue
        version_entries.append((parsed, entry))

    version_entries.sort(key=lambda item: item[0], reverse=True)
    kept_non_pinned = 0
    for _parsed, entry in version_entries:
        try:
            entry_resolved = entry.resolve(strict=False)
        except OSError:
            entry_resolved = entry
        if entry_resolved in resolved_keep:
            continue
        if kept_non_pinned < max_keep:
            kept_non_pinned += 1
            continue
        shutil.rmtree(entry, ignore_errors=True)


def _restart_daemon_if_running(
    *,
    env: dict[str, str],
    restart_executable: str,
    state_dir: str | None,
) -> tuple[bool, str | None]:
    state: RuntimeState | None = load_runtime_state(env)
    if state is None or not is_owned_runtime_process(state):
        return False, None

    terminate_process(state.pid)
    clear_runtime_state(env)

    cmd = [
        restart_executable,
        "start",
        "--host",
        state.host,
        "--port",
        str(state.port),
        "--no-open-browser",
    ]
    if state_dir:
        cmd.extend(["--state-dir", state_dir])
    if state.launch is not None:
        # Positive flags also work with releases before durable opt-ins. The
        # snapshot keeps the newer launcher from enabling pending preferences.
        cmd.extend(state.launch.arguments(include_disabled=False))
    elif not is_loopback_host(state.host):
        cmd.append("--allow-remote")  # A legacy managed non-loopback bind already required it.
    writes = state.launch.project_writes if state.launch is not None else ProjectWriteOptions()
    restart_env = {**env, MANAGED_PROJECT_WRITES_ENV: json.dumps(asdict(writes))}
    try:
        proc = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            env=restart_env,
            timeout=60.0,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, f"Updated binary, but restarting daemon failed: {error}"

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        return False, f"Updated binary, but restarting daemon failed: {detail}"
    return True, None


def _default_homebrew_runner(cmd: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
    except OSError as error:
        raise UpdateError(f"failed to execute {' '.join(cmd)}: {error}") from error


def perform_update(
    *,
    current_version: str = __version__,
    target_version: str | None = None,
    check_only: bool = False,
    force: bool = False,
    restart: bool = True,
    state_dir: str | None = None,
    install_dir: str | Path | None = None,
    bin_dir: str | Path | None = None,
    env: dict[str, str] | None = None,
    frozen: bool | None = None,
    executable: Path | str | None = None,
    argv0: str | None = None,
    home: Path | None = None,
    homebrew_runner: Callable[[list[str], dict[str, str]], subprocess.CompletedProcess[str]] | None = None,
) -> UpdateResult:
    """Check for or install a release of Harness Asset Manager."""
    active_env = dict(os.environ) if env is None else dict(env)
    normalized_current = normalize_version(current_version)
    channel = detect_install_channel(
        frozen=frozen,
        executable=executable,
        env=active_env,
    )
    target = resolve_release_target()
    release = (
        resolve_release_for_version(target_version, env=active_env, target=target)
        if target_version is not None
        else fetch_latest_release(env=active_env, target=target)
    )

    if target_version is not None:
        up_to_date = release.version == normalized_current
    else:
        up_to_date = parse_semver(release.version) <= parse_semver(normalized_current)

    if check_only:
        if up_to_date:
            msg = f"Already up to date ({normalized_current}; latest is {release.version})."
        else:
            msg = f"Update available: {normalized_current} -> {release.version} (channel: {channel})."
        return UpdateResult(
            channel=channel,
            current_version=normalized_current,
            target_version=release.version,
            updated=False,
            up_to_date=up_to_date,
            check_only=True,
            message=msg,
        )

    if channel == "source":
        raise UpdateError(
            "Installed from a source checkout. Update with: git pull && npm run build"
        )
    if channel == "npm":
        raise UpdateError(
            "Installed via npm. Update with: npm install -g @execsumo/harness-asset-manager@latest"
        )

    if channel == "homebrew":
        if up_to_date and not force:
            return UpdateResult(
                channel=channel,
                current_version=normalized_current,
                target_version=release.version,
                updated=False,
                up_to_date=True,
                check_only=False,
                message=f"Already up to date ({normalized_current}).",
            )
        runner = homebrew_runner or _default_homebrew_runner
        cmd = ["brew", "upgrade", "harness-asset-manager"]
        proc = runner(cmd, active_env)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
            raise UpdateError(f"Homebrew upgrade failed: {detail}")
        restarted = False
        restart_warning: str | None = None
        if restart:
            brew_bin = (
                shutil.which("ham", path=active_env.get("PATH"))
                or shutil.which("harnessam", path=active_env.get("PATH"))
                or str(executable if executable is not None else sys.executable)
            )
            restarted, restart_warning = _restart_daemon_if_running(
                env=active_env,
                restart_executable=brew_bin,
                state_dir=state_dir,
            )
        message = f"Updated via Homebrew to {release.version}."
        if restart_warning:
            message = f"{message} {restart_warning}"
        return UpdateResult(
            channel=channel,
            current_version=normalized_current,
            target_version=release.version,
            updated=True,
            up_to_date=False,
            check_only=False,
            message=message,
            restarted=restarted,
            command=" ".join(cmd),
        )

    # Standalone binary channel
    install_root, resolved_bin_dir = resolve_standalone_paths(
        executable=executable,
        argv0=argv0,
        home=home,
        install_dir=install_dir,
        bin_dir=bin_dir,
        env=active_env,
    )
    if up_to_date and not force:
        return UpdateResult(
            channel=channel,
            current_version=normalized_current,
            target_version=release.version,
            updated=False,
            up_to_date=True,
            check_only=False,
            message=f"Already up to date ({normalized_current}).",
            install_dir=str(install_root),
            bin_dir=str(resolved_bin_dir),
        )

    install_root.mkdir(parents=True, exist_ok=True)
    final_version_dir = install_root / release.tag
    installed_binary = final_version_dir / "harness-asset-manager"

    with tempfile.TemporaryDirectory(prefix="ham-update-dl-") as dl_tmp:
        dl_dir = Path(dl_tmp)
        tarball_path = dl_dir / release.artifact_name
        _download_to_file(release.artifact_url, tarball_path, env=active_env)
        checksum_text = _urlopen_bytes(
            release.checksum_url,
            env=active_env,
            timeout=30.0,
        ).decode("utf-8")
        _verify_sha256(tarball_path, checksum_text)

        staging_parent = Path(
            tempfile.mkdtemp(prefix=f".staging-{release.tag}-", dir=install_root)
        )
        try:
            extracted_bundle = _safe_extract_tar_gz(tarball_path, staging_parent / "extract")
            staged_binary = extracted_bundle / "harness-asset-manager"
            _smoke_check_binary(staged_binary, release.version)
            _install_bundle_atomic(extracted_bundle, final_version_dir)
        finally:
            shutil.rmtree(staging_parent, ignore_errors=True)

    symlink_paths: list[str] = []
    for name in BIN_SYMLINK_NAMES:
        link_path = resolved_bin_dir / name
        _atomic_symlink(link_path, installed_binary)
        symlink_paths.append(str(link_path))

    active_exe = Path(executable if executable is not None else sys.executable)
    keep_dirs = {final_version_dir}
    if active_exe.parent.is_dir():
        keep_dirs.add(active_exe.parent)
    _prune_old_versions(install_root, keep_dirs=keep_dirs, max_keep=2)

    restarted = False
    restart_warning = None
    if restart:
        restarted, restart_warning = _restart_daemon_if_running(
            env=active_env,
            restart_executable=str(installed_binary),
            state_dir=state_dir,
        )

    message = f"Updated harness-asset-manager from {normalized_current} to {release.version}."
    if restart_warning:
        message = f"{message} {restart_warning}"

    return UpdateResult(
        channel=channel,
        current_version=normalized_current,
        target_version=release.version,
        updated=True,
        up_to_date=False,
        check_only=False,
        message=message,
        install_dir=str(final_version_dir),
        bin_dir=str(resolved_bin_dir),
        symlinks=tuple(symlink_paths),
        restarted=restarted,
    )


__all__ = [
    "BIN_SYMLINK_NAMES",
    "DEFAULT_UPDATE_REPO",
    "InstallChannel",
    "ReleaseInfo",
    "UpdateError",
    "UpdateResult",
    "detect_install_channel",
    "fetch_latest_release",
    "normalize_version",
    "parse_semver",
    "perform_update",
    "resolve_release_for_version",
    "resolve_release_target",
    "resolve_standalone_paths",
]
