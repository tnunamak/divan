import os
import shutil
import subprocess

from divan import exe, land, lock


def test_git_planted_in_the_current_folder_is_not_run(tmp_path, monkeypatch):
    """A corpus is untrusted: running divan from inside one must not run a git it contains."""
    real = shutil.which("git")
    box, marker = tmp_path / "corpus", tmp_path / "ran"
    box.mkdir()
    (box / "git.exe").write_bytes(b"not a program")
    (box / "git.cmd").write_text(f"@echo off\r\necho x> {marker}\r\n")
    (box / "git").write_text(f"#!/bin/sh\ntouch {marker}\n")
    (box / "git").chmod(0o755)
    monkeypatch.chdir(box)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(os.path.dirname(real))]))
    assert os.path.samefile(exe.git_exe(), real)
    assert land.git(box, "--version").stdout.startswith("git version")
    assert subprocess.run([*land.git_cmd(), "--version"], capture_output=True).returncode == 0
    assert not marker.exists()


def test_lock_is_exclusive_until_the_holder_closes(tmp_path):
    path = tmp_path / "x.lock"
    first, second = os.open(path, os.O_RDWR | os.O_CREAT), os.open(path, os.O_RDWR)
    try:
        assert lock.try_lock(first)
        assert not lock.try_lock(second)
        os.close(first)
        lock.lock(second)   # returns at once now
    finally:
        os.close(second)
