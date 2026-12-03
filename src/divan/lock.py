"""One exclusive lock on byte 0 of an open file: fcntl.flock on POSIX, msvcrt.locking on Windows.

The lock is held until the descriptor is closed, so callers just close the file. Windows may lock
a range past the end of the file, so an empty lock file works.
"""
import errno
import os
import time

if os.name == "nt":
    import msvcrt

    def try_lock(fd: int) -> bool:
        """Take the lock without waiting; False if another process holds it."""
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as e:
            if e.errno in (errno.EACCES, errno.EDEADLOCK):   # another process holds it
                return False
            raise
        return True
else:
    import fcntl

    def try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:   # another process holds it
            return False
        return True


def lock(fd: int) -> None:
    """Wait for the lock. (msvcrt's own blocking mode gives up after ten seconds, so poll.)"""
    while not try_lock(fd):
        time.sleep(0.05)
