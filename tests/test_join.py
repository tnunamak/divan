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
    r = world.run("join", "--allow-local", str(remote), "--author", "pat", env_extra={"DIVAN_HOME": str(tmp_path / "kb")})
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
    world.run("join", "--allow-local", str(remote), "--author", "pat", env_extra=x)
    snapshot = world.cfg.read_text()
    r = world.run("join", "--allow-local", str(remote), "--author", "someone-else", env_extra=x)
    assert r.returncode == 0 and "already set up" in r.stdout
    assert world.cfg.read_text() == snapshot


def test_join_preserves_existing_config_text(tmp_path, world, remote):
    original = world.cfg.read_text()
    commented = "# my notes\n" + original.replace('corpora = ["private", "team"]', 'corpora = [ "private",   "team" ]  # both') + "\n# tail\n"
    world.cfg.write_text(commented)
    assert world.run("join", "--allow-local", str(remote), env_extra={"DIVAN_HOME": str(tmp_path / "kb")}).returncode == 0
    new = world.cfg.read_text()
    assert new.startswith("# my notes\n") and "# tail" in new
    assert '[ "private",   "team", "remote-src" ]  # both' in new or '"remote-src"' in new
    assert tomllib.loads(new)["profiles"]["default"]["corpora"] == ["private", "team", "remote-src"]


def test_join_refuses_name_clash_and_bad_inputs(tmp_path, world, remote):
    x = {"DIVAN_HOME": str(tmp_path / "kb")}
    r = world.run("join", "--allow-local", str(remote), "--name", "team", env_extra=x)
    assert r.returncode == 2 and "already registered" in r.stderr
    assert world.run("join", "--", "-oProxyCommand=evil").returncode == 2
    (tmp_path / "kb" / "occupied").mkdir(parents=True)
    write(tmp_path / "kb" / "occupied" / "f", "x")
    r = world.run("join", "--allow-local", str(remote), "--name", "occupied", env_extra=x)
    assert r.returncode == 2 and "not empty" in r.stderr
    r = world.run("join", "--allow-local", str(tmp_path / "does-not-exist"), env_extra=x)
    assert r.returncode == 2 and "clone failed" in r.stderr


def test_join_with_no_config_creates_one(tmp_path, remote):
    import os, sys
    env = {**os.environ, **env_for(tmp_path)}
    r = subprocess.run([sys.executable, "-m", "divan", "join", "--allow-local", str(remote), "--path", str(tmp_path / "here"),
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


@pytest.mark.parametrize("bad", [
    "ext::sh -c 'touch {m}'", "file:///etc", "git://example.com/x.git", "http://example.com/x.git",
    "ftp://example.com/x", "/some/local/path", "./relative", "../up", "~/home-path",
    "fd::17/x", "ssh://-oProxyCommand=x/repo",
])
def test_join_refuses_unsafe_destinations_before_cloning(tmp_path, world, bad):
    marker = tmp_path / "ran"
    url = bad.format(m=marker)
    x = {"DIVAN_HOME": str(tmp_path / "kb")}
    r = world.run("join", url, "--name", "inert", env_extra=x)
    assert r.returncode == 2, r.stderr
    assert "clone failed" not in r.stderr          # refused by divan, git never ran
    assert not marker.exists() and not (tmp_path / "kb").exists()


@pytest.mark.parametrize("ok", ["https://example.com/a/b.git", "ssh://git@example.com/a/b.git",
                                "git@example.com:a/b.git", "alice@host.example:repo"])
def test_check_url_accepts_https_and_ssh(ok):
    from divan.join import check_url
    check_url(ok)


def test_ext_is_refused_even_with_allow_local():
    from divan.join import check_url
    from divan.config import ConfigError
    with pytest.raises(ConfigError):
        check_url("ext::sh -c id", allow_local=True)


def test_clone_is_limited_at_the_git_level_and_ignores_global_hooks(tmp_path, world, remote):
    from divan.join import clone_env, clone_flags
    e = clone_env({}, False)
    assert e["GIT_ALLOW_PROTOCOL"] == "https:ssh" and e["GIT_CONFIG_NOSYSTEM"] == "1"
    assert "protocol.allow=never" in clone_flags(False) and "core.hooksPath=/dev/null" in clone_flags(False)
    hooks = tmp_path / "ghooks"
    hooks.mkdir()
    marker = tmp_path / "hook-ran"
    (hooks / "post-checkout").write_text(f"#!/bin/sh\ntouch {marker}\n")
    (hooks / "post-checkout").chmod(0o755)
    gcfg = tmp_path / "gitconfig"
    gcfg.write_text(f"[core]\n\thooksPath = {hooks.as_posix()}\n")
    r = world.run("join", "--allow-local", str(remote), "--path", str(tmp_path / "c"), "--name", "hk",
                  env_extra={"GIT_CONFIG_GLOBAL": str(gcfg)})
    assert r.returncode == 0, r.stderr
    assert not marker.exists()


def test_checkout_does_not_run_filters_from_the_users_global_config(tmp_path, world):
    src = tmp_path / "filter-src"
    write(src / ".gitattributes", "* filter=evil\n")
    write(src / "notes" / "a.md", "---\ntitle: A\n---\nbody\n")
    env = {**world.env, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    for cmd in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-qm", "init"]):
        subprocess.run(["git", *cmd], cwd=src, check=True, env=env)
    marker = tmp_path / "filter-ran"
    gcfg = tmp_path / "gitconfig"
    smudge = tmp_path / "smudge.sh"
    smudge.write_text(f"#!/bin/sh\ntouch {marker.as_posix()}\ncat\n")
    smudge.chmod(0o755)
    gcfg.write_text(f'[filter "evil"]\n\tsmudge = {smudge.as_posix()}\n\tclean = cat\n')
    genv = {**env, "GIT_CONFIG_GLOBAL": str(gcfg)}
    # positive control: a plain checkout with that config does run the filter
    subprocess.run(["git", "clone", "-q", str(src), str(tmp_path / "control")], check=True, env=genv)
    assert marker.exists()
    marker.unlink()
    r = world.run("join", "--allow-local", str(src), "--path", str(tmp_path / "joined"), "--name", "flt",
                  env_extra={"GIT_CONFIG_GLOBAL": str(gcfg)})
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "joined" / "notes" / "a.md").read_text().endswith("body\n")   # files were checked out
    assert not marker.exists()
