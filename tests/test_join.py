import subprocess
import tomllib

import pytest

from conftest import write
from divan.join import default_name, register


@pytest.fixture
def remote(tmp_path):
    src = tmp_path / "remote-src"
    write(src / "notes" / "a.md", "---\ntitle: Found me\n---\nbody about tigers\n")
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com", "PATH": "/usr/bin:/bin"}
    for cmd in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "init"]):
        subprocess.run(["git", *cmd], cwd=src, check=True, env=env)
    return src


def env_for(tmp_path):
    return {"DIVAN_CONFIG": str(tmp_path / "home" / "config.toml"), "DIVAN_HOME": str(tmp_path / "home" / "kb"),
            "DIVAN_CACHE": str(tmp_path / "cache")}


def test_join_clones_registers_and_is_searchable(tmp_path, world, remote):
    r = world.run("join", str(remote), "--author", "pat", env_extra={"DIVAN_HOME": str(tmp_path / "kb")})
    assert r.returncode == 0, r.stderr
    dest = tmp_path / "kb" / "remote-src"
    assert (dest / "notes" / "a.md").exists() and str(dest) in r.stdout
    cfg = tomllib.loads(world.cfg.read_text())
    assert cfg["corpora"]["remote-src"]["path"] == str(dest)
    assert cfg["corpora"]["remote-src"]["remote"] == str(remote)
    assert "remote-src" in cfg["profiles"]["default"]["corpora"]
    assert "remote-src" not in cfg["profiles"]["team"]["corpora"]
    assert cfg["vars"]["author"] == "pat"
    assert "remote-src:notes/a.md" in world.run("find", "tigers").stdout


def test_join_is_idempotent_and_keeps_existing_author(tmp_path, world, remote):
    x = {"DIVAN_HOME": str(tmp_path / "kb")}
    world.run("join", str(remote), "--author", "pat", env_extra=x)
    snapshot = world.cfg.read_text()
    r = world.run("join", str(remote), "--author", "someone-else", env_extra=x)
    assert r.returncode == 0 and "already set up" in r.stdout
    assert world.cfg.read_text() == snapshot


def test_join_preserves_existing_config_text(tmp_path, world, remote):
    original = world.cfg.read_text()
    commented = "# my notes\n" + original.replace('corpora = ["private", "team"]', 'corpora = [ "private",   "team" ]  # both') + "\n# tail\n"
    world.cfg.write_text(commented)
    assert world.run("join", str(remote), env_extra={"DIVAN_HOME": str(tmp_path / "kb")}).returncode == 0
    new = world.cfg.read_text()
    assert new.startswith("# my notes\n") and "# tail" in new
    assert '[ "private",   "team", "remote-src" ]  # both' in new or '"remote-src"' in new
    assert tomllib.loads(new)["profiles"]["default"]["corpora"] == ["private", "team", "remote-src"]


def test_join_refuses_name_clash_and_bad_inputs(tmp_path, world, remote):
    x = {"DIVAN_HOME": str(tmp_path / "kb")}
    r = world.run("join", str(remote), "--name", "team", env_extra=x)
    assert r.returncode == 2 and "already registered" in r.stderr
    assert world.run("join", "--", "-oProxyCommand=evil").returncode == 2
    (tmp_path / "kb" / "occupied").mkdir(parents=True)
    write(tmp_path / "kb" / "occupied" / "f", "x")
    r = world.run("join", str(remote), "--name", "occupied", env_extra=x)
    assert r.returncode == 2 and "not empty" in r.stderr
    r = world.run("join", str(tmp_path / "does-not-exist"), env_extra=x)
    assert r.returncode == 2 and "clone failed" in r.stderr


def test_join_with_no_config_creates_one(tmp_path, remote):
    import os, sys
    env = {**os.environ, **env_for(tmp_path)}
    r = subprocess.run([sys.executable, "-m", "divan", "join", str(remote), "--path", str(tmp_path / "here"),
                        "--name", "kb"], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    cfg = tomllib.loads((tmp_path / "home" / "config.toml").read_text())
    assert cfg["corpora"]["kb"]["path"] == str(tmp_path / "here")
    r = subprocess.run([sys.executable, "-m", "divan", "find", "tigers"], env=env, capture_output=True, text=True)
    assert "kb:notes/a.md" in r.stdout


@pytest.mark.parametrize("before,after", [
    ('[profiles.default]\ncorpora = []\n', ["n"]),
    ('[profiles.default]\ncorpora = ["a"]\n', ["a", "n"]),
    ('[profiles.default]\ncorpora = ["a",]\n', ["a", "n"]),
    ('[profiles.default]\ncorpora = [\n  "a",\n  "b"\n]\n', ["a", "b", "n"]),
    ('[profiles.default]\ncorpora = [\n    "a",\n]\nwrite = "a"\n', ["a", "n"]),
    ('[profiles.default]\nwrite = "a"\n', ["n"]),
])
def test_default_profile_edit_shapes(tmp_path, before, after):
    cfg = tmp_path / "c.toml"
    cfg.write_text('[corpora.a]\npath = "/x"\n[corpora.b]\npath = "/y"\n' + before)
    register(cfg, "n", tmp_path / "n", "u", None)
    assert tomllib.loads(cfg.read_text())["profiles"]["default"]["corpora"] == after


def test_vars_table_existing_without_author(tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text('[vars]\nteam = "x"\n')
    register(cfg, "n", tmp_path / "n", "u", "pat")
    assert tomllib.loads(cfg.read_text())["vars"] == {"team": "x", "author": "pat"}


def test_default_name():
    assert default_name("https://github.com/o/knowledge-new.git") == "knowledge-new"
    assert default_name("git@github.com:o/kb") == "kb"
    assert default_name("/tmp/x/kb/") == "kb"
