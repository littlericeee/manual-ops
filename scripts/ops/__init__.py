"""Shared constants and exit codes for manual-ops CLI."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
import sys
from pathlib import Path
from typing import TypeVar, cast

_F = TypeVar("_F", bound=Callable)


@contextmanager
def workspace_lock(workspace_dir: Path) -> Iterator[None]:
    """Serialize cooperating processes on a stable inode, including after a crash."""
    with (workspace_dir / ".manual-ops.lock").open("a+b") as lock:
        if sys.platform == "win32":  # Windows byte-range locks can extend beyond EOF.
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        yield  # Closing the descriptor releases either lock.


def workspace_locked(function: _F) -> _F:
    @wraps(function)
    def locked(workspace_dir, *args, **kwargs):
        if not workspace_dir.is_dir():
            return function(workspace_dir, *args, **kwargs)
        with workspace_lock(workspace_dir):
            return function(workspace_dir, *args, **kwargs)
    return cast(_F, locked)


CONTRACT_VERSION = "1.0.0"

EXIT_OK = 0
EXIT_INVALID_ARGS = 2
EXIT_CONTRACT = 10
EXIT_POLICY = 11
EXIT_INTEGRITY = 12
EXIT_CAPABILITY = 13
EXIT_SANITIZE = 14
