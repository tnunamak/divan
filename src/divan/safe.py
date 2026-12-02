"""One boundary for every path divan reads or writes inside a corpus."""
import os
from pathlib import Path

from .config import ConfigError


def real(p) -> Path:
    return Path(os.path.realpath(p))


def is_inside(root, p) -> bool:
    try:
        real(p).relative_to(real(root))
        return True
    except ValueError:
        return False


def contain(root, p, what: str = "path") -> Path:
    """Return the real path of p, or raise if it resolves outside root."""
    r = real(p)
    try:
        r.relative_to(real(root))
    except ValueError:
        raise ConfigError(f"{what} {p} resolves outside the corpus {root}") from None
    return r
