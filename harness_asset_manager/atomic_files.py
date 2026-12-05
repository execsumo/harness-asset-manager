from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep
from typing import Callable, Iterator

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def atomic_write_text(path: Path, content: str, *, follow_symlinks: bool = False) -> None:
    """Write ``content`` to ``path`` via a temp file and ``os.replace``.

    ``os.replace`` onto a symlink **destroys the symlink** and leaves a regular file
    in its place — the same mechanism by which a harness's own atomic editor breaks a
    binding we created. So the default refuses a symlink destination outright: any
    future caller pointed at a binding path fails loudly instead of silently orphaning
    the store entry.

    ``follow_symlinks=True`` is the opt-in for the legitimate case — writing a
    harness-owned config file that the *user* has symlinked into a dotfiles repo. There
    we resolve the link and replace the real file behind it, so their symlink survives.
    """
    if path.is_symlink():
        if not follow_symlinks:
            raise ValueError(
                f"refusing to atomically write over the symlink at {path}: "
                "os.replace would destroy the link. Pass follow_symlinks=True to "
                "write through it instead."
            )
        path = Path(os.path.realpath(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _bounded_lock(attempt: Callable[[], None], timeout: float) -> None:
    deadline = monotonic() + timeout
    while True:
        try:
            attempt()
            return
        except (BlockingIOError, PermissionError):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for a file lock.") from None
            sleep(min(0.05, remaining))


@contextmanager
def file_lock(
    lock_path: Path, *, shared: bool = False, timeout: float | None = None,
) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        if shared:
            raise OSError("Shared file locks are unavailable on this platform.")
        with open(lock_path, "a+b") as lock_fd:
            lock_fd.seek(0)
            lock_fd.write(b"\0")
            lock_fd.flush()
            lock_fd.seek(0)
            if timeout is None:
                msvcrt.locking(lock_fd.fileno(), msvcrt.LK_LOCK, 1)
            else:
                _bounded_lock(lambda: msvcrt.locking(lock_fd.fileno(), msvcrt.LK_NBLCK, 1), timeout)
            try:
                yield
            finally:
                lock_fd.seek(0)
                msvcrt.locking(lock_fd.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        with open(lock_path, "a+b") as lock_fd:
            mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            if timeout is None:
                fcntl.flock(lock_fd.fileno(), mode)
            else:
                _bounded_lock(lambda: fcntl.flock(lock_fd.fileno(), mode | fcntl.LOCK_NB), timeout)
            try:
                yield
            finally:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
