import json
import os
import shutil
import subprocess
import sys

from conftest import write


def _fake_git(fake, log):
    real = shutil.which("git")
    assert real
    if os.name == "nt":
        py = fake / "_git_wrap.py"
        py.write_text(
            f'import subprocess, sys\n'
            f'with open({str(log)!r}, "a", encoding="utf-8") as f:\n'
            f'    f.write(" ".join(sys.argv[1:]) + "\\n")\n'
            f'sys.exit(subprocess.run([{real!r}, *sys.argv[1:]]).returncode)\n',
            encoding="utf-8",
        )
        (fake / "git.cmd").write_text(f'@echo off\r\n"{sys.executable}" "{py}" %*\r\n', encoding="utf-8")
        return str(fake) + os.pathsep + os.environ.get("PATH", "")
    (fake / "git").write_text(f'#!/bin/sh\necho "$@" >> "{log}"\nexec "{real}" "$@"\n')
    (fake / "git").chmod(0o755)
    return f"{fake}:/usr/bin:/bin"


def g(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout


def setup_repo(world, tmp):
    bare = tmp / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    g(world.team, "init", "-q", "-b", "main")
    g(world.team, "add", "-A")
    g(world.team, "-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-qm", "init")
    g(world.team, "remote", "add", "origin", str(bare))
    g(world.team, "push", "-q", "-u", "origin", "main")
    return bare


def test_land_commits_only_named_files_and_survives_race(world):
    bare = setup_repo(world, world.tmp)
    # another clone pushes first, forcing a rebase
    other = world.tmp / "other"
    subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True)
    write(other / "elsewhere.md", "x\n")
    g(other, "add", "."); g(other, "-c", "user.name=o", "-c", "user.email=o@e.x", "commit", "-qm", "o"); g(other, "push", "-q")

    write(world.team / "notes" / "new1.md", "---\ntitle: N1\nstatus: draft\n---\nbody\n")
    write(world.team / "notes" / "unrelated.md", "---\ntitle: U\nstatus: draft\n---\nbody\n")
    write(world.team / "staged.md", "s\n")
    g(world.team, "add", "staged.md")
    r = world.run("land", str(world.team / "notes" / "new1.md"), "-m", "add n1", "--profile", "team")
    assert r.returncode == 0, r.stderr
    assert g(bare, "show", "--name-only", "--format=", "main").split() == ["notes/new1.md"]
    assert "notes/unrelated.md" not in g(world.team, "ls-files")
    assert "staged.md" in g(world.team, "diff", "--cached", "--name-only")  # still staged, not committed
    assert g(bare, "log", "--format=%s", "main").split("\n")[0] == "add n1"
    assert "elsewhere.md" not in g(world.team, "ls-files")  # local branch is not moved by land
    sha = g(bare, "rev-parse", "main").strip()
    assert sha in r.stderr  # the pushed SHA is reported
    assert (world.team / "notes" / "new1.md").read_text().startswith("---\ntitle: N1")


def test_land_refuses_shared_corpus_with_errors(world):
    setup_repo(world, world.tmp)
    write(world.team / "notes" / "bad.md", "---\ntitle: B\nstatus: draft\n---\nsee /home/alice/x\n")
    r = world.run("land", str(world.team / "notes" / "bad.md"), "-m", "x", "--profile", "team")
    assert r.returncode == 2 and "local-path" in r.stderr
    assert "bad.md" not in g(world.team, "ls-files")


def test_land_rejects_file_outside_profile(world):
    r = world.run("land", str(world.priv / "notes" / "secret-plan.md"), "-m", "x", "--profile", "team")
    assert r.returncode == 2


def _set_remote(world, url):
    text = world.cfg.read_text()
    world.cfg.write_text(text.replace(f'path = {json.dumps(str(world.team))}',
                                      f'path = {json.dumps(str(world.team))}\nremote = {json.dumps(str(url))}'))


def test_land_refuses_when_push_remote_is_not_the_configured_one(world):
    bare = setup_repo(world, world.tmp)
    _set_remote(world, "https://github.com/acme/corpus.git")
    write(world.team / "notes" / "n.md", "---\ntitle: N\nstatus: draft\n---\nbody\n")
    r = world.run("land", str(world.team / "notes" / "n.md"), "-m", "m", "--profile", "team")
    assert r.returncode != 0
    assert "origin" in r.stderr and "configured" in r.stderr
    assert g(bare, "log", "--format=%s", "main").split("\n")[0] == "init"


def test_land_accepts_the_configured_remote(world):
    bare = setup_repo(world, world.tmp)
    _set_remote(world, str(bare))
    write(world.team / "notes" / "n.md", "---\ntitle: N\nstatus: draft\n---\nbody\n")
    r = world.run("land", str(world.team / "notes" / "n.md"), "-m", "m", "--profile", "team")
    assert r.returncode == 0, r.stderr


def test_ssh_and_https_forms_of_one_repo_are_equal():
    from divan.land import normalize_url as n
    same = {n("git@github.com:Acme/corpus.git"), n("https://github.com/Acme/corpus"),
            n("ssh://git@github.com/Acme/corpus.git/"), n("https://user:tok@github.com/Acme/corpus.git")}
    assert len(same) == 1
    assert n("git@github.com:Acme/other.git") not in same


def _land_n(world):
    write(world.team / "notes" / "n.md", "---\ntitle: N\nstatus: draft\n---\nbody\n")
    return world.run("land", str(world.team / "notes" / "n.md"), "-m", "m", "--profile", "team")


def test_changing_the_local_upstream_does_not_redirect_land(world):
    bare = setup_repo(world, world.tmp)
    g(world.team, "push", "-q", "origin", "main:other")
    g(world.team, "branch", "--set-upstream-to=origin/other")      # upstream now names another branch
    r = _land_n(world)
    assert r.returncode == 0, r.stderr
    assert g(bare, "show", "--name-only", "--format=", "main").split() == ["notes/n.md"]
    assert "notes/n.md" not in g(bare, "ls-tree", "-r", "--name-only", "other")


def test_configured_branch_wins_over_the_remote_default(world):
    bare = setup_repo(world, world.tmp)
    g(world.team, "push", "-q", "origin", "main:stage")
    text = world.cfg.read_text()
    world.cfg.write_text(text.replace(f'path = {json.dumps(str(world.team))}',
                                      f'path = {json.dumps(str(world.team))}\nbranch = "stage"'))
    r = _land_n(world)
    assert r.returncode == 0, r.stderr
    assert "notes/n.md" in g(bare, "ls-tree", "-r", "--name-only", "stage")
    assert "notes/n.md" not in g(bare, "ls-tree", "-r", "--name-only", "main")


def test_land_refuses_when_the_default_branch_cannot_be_read(world):
    bare = setup_repo(world, world.tmp)
    g(bare, "symbolic-ref", "HEAD", "refs/heads/does-not-exist")
    r = _land_n(world)
    assert r.returncode != 0 and "set `branch`" in r.stderr
    assert g(bare, "log", "--format=%s", "main").split("\n")[0] == "init"


def test_a_mismatched_remote_is_refused_before_the_remote_is_contacted(world):
    setup_repo(world, world.tmp)
    _set_remote(world, "https://github.com/acme/corpus.git")
    fake = world.tmp / "fakebin"
    fake.mkdir()
    log = world.tmp / "gitcalls"
    path = _fake_git(fake, log)
    write(world.team / "notes" / "n.md", "---\ntitle: N\nstatus: draft\n---\nbody\n")
    r = world.run("land", str(world.team / "notes" / "n.md"), "-m", "m", "--profile", "team",
                  env_extra={"PATH": path})
    assert r.returncode != 0 and "configured" in r.stderr
    calls = log.read_text()
    assert calls and not any(w in calls for w in ("ls-remote", " fetch", " push"))


def test_land_does_not_run_pre_push_or_other_hooks(world):
    bare = setup_repo(world, world.tmp)
    marker = world.tmp / "hook-ran"
    for name in ("pre-push", "reference-transaction", "post-commit"):
        hook = world.team / ".git" / "hooks" / name
        hook.write_text(f"#!/bin/sh\ntouch {marker}\nexit 0\n")
        hook.chmod(0o755)
    r = _land_n(world)
    assert r.returncode == 0, r.stderr
    assert "notes/n.md" in g(bare, "ls-tree", "-r", "--name-only", "main")
    assert not marker.exists()


def test_remote_identity_keeps_a_non_default_port():
    from divan.land import normalize_url as n
    base = n("git@github.com:o/r.git")
    assert n("ssh://git@github.com:2222/o/r.git") != base
    assert n("https://github.com:8443/o/r") != n("https://github.com/o/r")
    assert n("ssh://git@github.com:2222/o/r") == n("ssh://other@github.com:2222/o/r.git")
    # default ports and forms still match
    assert {base, n("ssh://git@github.com:22/o/r"), n("ssh://git@github.com/o/r.git/"),
            n("https://github.com/o/r"), n("https://github.com:443/o/r.git")} == {base}


def test_https_and_ssh_are_the_same_repo_only_on_known_hosts():
    from divan.land import normalize_url as n
    assert n("https://github.com/o/r") == n("git@github.com:o/r.git") == n("ssh://git@GitHub.com/o/r/")
    for host in ("gitlab.com", "bitbucket.org", "codeberg.org"):
        assert n(f"https://{host}/o/r") == n(f"git@{host}:o/r")
    # a self-hosted server: https and ssh can be two services
    assert n("https://git.example.com/o/r") != n("git@git.example.com:o/r")
    assert n("https://git.example.com/o/r") == n("https://GIT.example.com/o/r/")
    # ssh forms agree with each other
    assert n("ssh://git@git.example.com/o/r") == n("ssh://git@GIT.example.com:22/o/r/")
    assert n("ssh://git.example.com:2222/o/r") != n("git@git.example.com:o/r")


def test_land_refuses_https_vs_ssh_on_a_self_hosted_server_before_any_transport(world):
    setup_repo(world, world.tmp)
    g(world.team, "remote", "set-url", "origin", "git@git.example.com:acme/corpus.git")
    _set_remote(world, "https://git.example.com/acme/corpus.git")
    fake = world.tmp / "fakebin2"
    fake.mkdir()
    log = world.tmp / "gitcalls2"
    path = _fake_git(fake, log)
    write(world.team / "notes" / "n.md", "---\ntitle: N\nstatus: draft\n---\nbody\n")
    r = world.run("land", str(world.team / "notes" / "n.md"), "-m", "m", "--profile", "team",
                  env_extra={"PATH": path})
    assert r.returncode != 0 and "configured" in r.stderr
    assert not any(w in log.read_text() for w in ("ls-remote", " fetch", " push"))


def test_off_the_known_hosts_urls_must_be_equal_as_strings():
    from divan.land import normalize_url as n
    assert n("alice@h:r") != n("bob@h:r")                                   # different login users
    assert n("git@h:r") != n("ssh://git@h/r")                               # relative vs absolute path
    assert n("ssh://git@h:22/r") == n("ssh://git@h/r")                      # default port dropped
    assert n("git@h:r") == n("git@h:r/") == n("git@H:r")                     # slash, host case
    assert n("ssh://git@h/r") != n("ssh://git@h:2222/r")
    assert n("https://h/r") != n("ssh://h/r")
    assert n("git@h:Repo") != n("git@h:repo")                               # path case counts
    # on a known host the user still does not count
    assert n("alice@github.com:o/r") == n("bob@github.com:o/r")


def test_dot_git_matters_off_the_known_hosts_only():
    from divan.land import normalize_url as n
    assert n("ssh://h/notes") != n("ssh://h/notes.git")
    assert n("git@h:notes") != n("git@h:notes.git")
    assert n("https://h/notes") != n("https://h/notes.git")
    assert n("ssh://github.com/notes") == n("ssh://github.com/notes.git") == n("https://github.com/notes.git/")
