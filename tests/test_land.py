import subprocess

from conftest import write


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
