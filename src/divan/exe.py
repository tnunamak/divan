"""Find git (or any program) without ever looking in the current folder.

A cloned corpus is untrusted, and on Windows both `shutil.which` and CreateProcess search the
current folder before PATH, so a `git.exe` inside a corpus would run when you work there. Only
absolute PATH entries are searched.
"""
import os
from pathlib import Path

from .config import ConfigError

def find(name: str) -> str | None:
    """The absolute path of the first `name` on PATH, or None."""
    exts = [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e] if os.name == "nt" else [""]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip('"')
        if not os.path.isabs(entry):
            continue
        for ext in exts:
            path = os.path.join(entry, name + ext)
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
    return None


def git_exe() -> str:
    path = find("git")
    if path is None:
        raise ConfigError("git was not found on PATH")
    return path


 
def _windows_git_tool(name: str, git_path: str) -> str | None:
    """Git for Windows often leaves its Unix tools off PATH; use its trusted installation."""
    bindir = Path(git_path).resolve().parent
    if bindir.name.lower() not in ("bin", "cmd"):
        return None
    root = bindir.parent
    if root.name.lower() in ("mingw32", "mingw64", "clangarm64"):
        root = root.parent
    tool = root / "usr" / "bin" / f"{name}.exe"
    return str(tool) if tool.is_file() and os.access(tool, os.X_OK) else None


def find_git_tool(name: str) -> str | None:
    """Absolute PATH first; only on Windows, fall back to the Git installation on that PATH."""
    return find(name) or (_windows_git_tool(name, git_exe()) if os.name == "nt" else None)
