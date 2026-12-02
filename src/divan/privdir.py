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

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


def open_dir(path: Path, create: bool, forbidden_mode: int) -> int | None:
    """A descriptor for `path`, or None if it is unsafe or unavailable. A folder divan creates is
    0700. An existing one is refused when it is a symlink, not owned by you, or has any of the
    permission bits in `forbidden_mode` (0o022: others may write; 0o077: others may do anything)."""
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


def create_file(fd: int, name: str, excl: bool, mode: int = 0o600) -> int:
    """Create (or, without excl, open) `name` inside the folder; returns the file descriptor."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0) | (os.O_EXCL if excl else 0)
    return os.open(name, flags, mode, dir_fd=fd)


def exists(fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
        return True
    except OSError:
        return False
