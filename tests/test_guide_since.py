import datetime
import os

from conftest import write


def test_guide_defaults_and_declared(world):
    # team has no guide file at all
    r = world.run("guide", "team")
    assert r.returncode == 2 and "no guide" in r.stderr
    write(world.team / "README.md", "readme text\n")
    assert world.run("guide", "team").stdout == "readme text\n"
    write(world.team / "CLAUDE.md", "claude text\n")
    assert world.run("guide", "team").stdout == "claude text\n"
    write(world.team / "AGENTS.md", "agents text\n")
    assert world.run("guide", "team").stdout == "agents text\n"
    write(world.team / "docs" / "how.md", "declared\n")
    toml = (world.team / "divan.toml").read_text()
    write(world.team / "divan.toml", toml.replace("shared = true", 'shared = true\nguide = "docs/how.md"', 1))
    assert world.run("guide", "team").stdout == "declared\n"


def test_guide_declared_but_missing_is_an_error(world):
    toml = (world.team / "divan.toml").read_text()
    write(world.team / "divan.toml", toml.replace("shared = true", 'shared = true\nguide = "nope.md"', 1))
    r = world.run("guide", "team")
    assert r.returncode == 2 and "nope.md" in r.stderr


def test_guide_without_name_uses_write_corpus_and_refuses_escape(world):
    write(world.priv / "AGENTS.md", "private guide\n")
    assert world.run("guide").stdout == "private guide\n"
    outside = world.tmp / "outside.md"
    outside.write_text("secret")
    toml = (world.team / "divan.toml").read_text()
    write(world.team / "divan.toml", toml.replace("shared = true", 'shared = true\nguide = "../outside.md"', 1))
    r = world.run("guide", "team")
    assert r.returncode != 0 and "secret" not in r.stdout


def test_new_points_at_the_guide(world):
    write(world.priv / "AGENTS.md", "g\n")
    r = world.run("new", "--corpus", "private", "--title", "Hello there")
    assert r.returncode == 0 and "divan guide private" in r.stderr
    assert r.stdout.strip().endswith(".md")  # stdout stays the path alone


def test_list_since(world):
    today = datetime.date.today()
    write(world.team / "notes" / "new.md", f"---\ntitle: Fresh\nstatus: x\ndate: {today}\n---\nb\n")
    write(world.team / "notes" / "old.md", f"---\ntitle: Stale\nstatus: x\ndate: {today - datetime.timedelta(days=60)}\n---\nb\n")
    out = world.run("list", "--profile", "team", "--since", "7d").stdout
    assert "Fresh" in out and "Stale" not in out
    assert "Stale" in world.run("list", "--profile", "team", "--since", "3m").stdout
    # no date field: falls back to mtime
    p = world.team / "notes" / "retry.md"
    old = (datetime.datetime.now() - datetime.timedelta(days=90)).timestamp()
    os.utime(p, (old, old))
    out = world.run("list", "--profile", "team", "--since", "30d").stdout
    assert "Team retry guide" not in out and "other.md" in out
    r = world.run("list", "--since", "soon")
    assert r.returncode == 2 and "7d" in r.stderr
