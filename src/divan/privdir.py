"""Small helper for folders divan writes into from hooks (session state, the hook log).

The folder is opened once with O_DIRECTORY|O_NOFOLLOW and checked on that descriptor (owned by
you, not writable by others); every later create, stat, list and unlink is relative to the
descriptor with O_NOFOLLOW, so a symlink swapped in afterwards cannot redirect it.

The state and log roots are trusted as named by your environment (XDG_STATE_HOME, DIVAN_HOOK_LOG):
only the final folder and its contents are pinned, not its ancestors. See SECURITY.md, "Threat model".
"""
import os
import stat
from pathlib import Path

POSIX = os.name != "nt"
DIR_FLAGS = (
    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    if POSIX else 0
)


def open_dir(path: Path, create: bool, forbidden_mode: int) -> int | Path | None:
    """A handle for `path` (fd on POSIX, Path on Windows), or None if unsafe/unavailable."""
    if not POSIX:
        try:
            if path.is_symlink():
                return None
            if not path.exists():
                if not create:
                    return None
                path.mkdir(parents=True, exist_ok=True)
            if not path.is_dir() or path.is_symlink():
                return None
            return path
        except OSError:
            return None
    try:
        try:
            fd = os.open(path, DIR_FLAGS)
        except FileNotFoundError:
            if not create:
                return None
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.mkdir(path, 0o700)
            except FileExistsError:
                pass
            fd = os.open(path, DIR_FLAGS)
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & forbidden_mode:
            os.close(fd)
            return None
        return fd
    except OSError:
        return None


def close_dir(handle: int | Path) -> None:
    if isinstance(handle, int):
        os.close(handle)


def create_file(handle: int | Path, name: str, excl: bool, mode: int = 0o600) -> int:
    """Create (or, without excl, open) `name` inside the folder; returns the file descriptor."""
    if isinstance(handle, Path):
        flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if excl else 0)
        return os.open(handle / name, flags, mode)
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0) | (os.O_EXCL if excl else 0)
    return os.open(name, flags, mode, dir_fd=handle)


def exists(handle: int | Path, name: str) -> bool:
    try:
        if isinstance(handle, Path):
            os.lstat(handle / name)
        else:
            os.stat(name, dir_fd=handle, follow_symlinks=False)
        return True
    except OSError:
        return False


def listdir(handle: int | Path) -> list[str]:
    return os.listdir(handle)


def lstat(handle: int | Path, name: str) -> os.stat_result:
    if isinstance(handle, Path):
        return os.lstat(handle / name)
    return os.stat(name, dir_fd=handle, follow_symlinks=False)


def unlink(handle: int | Path, name: str) -> None:
    if isinstance(handle, Path):
        os.unlink(handle / name)
    else:
        os.unlink(name, dir_fd=handle)
