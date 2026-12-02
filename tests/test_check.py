import json

import pytest
from conftest import jq, write

CLEAN = "---\ntitle: Clean\nstatus: draft\n---\nNothing sensitive; see https://example.com/home/x and team:notes/retry.md.\n"

LEAKS = {
    "local-path": "see /home/alice/code/x",
    "local-path2": "see ~/code/x",
    "local-path3": "at /Users/bob/dev",
    "private-ip": "host 192.168.1.20 is up",
    "private-ip2": "host 10.0.3.4 is up",
    "private-ip3": "host 172.20.0.9 is up",
    "email": "mail bob@corp.test now",
    "secret": "-----BEGIN RSA PRIVATE KEY-----",
    "secret2": "token ghp_" + "a" * 36,
    "secret3": "key AKIA" + "A" * 16,
    "secret4": "xoxb-1234567890-abcdefghij",
    "secret5": "sk-" + "a" * 30,
    "secret6": "password=hunter2",
    "private-corpus-link": "see [x](private:notes/secret-plan.md) or private:notes/secret-plan.md",
}


def rules(world, name, body):
    write(world.team / "notes" / f"{name}.md", f"---\ntitle: T\nstatus: draft\n---\n{body}\n")
    r = jq(world.run("check", f"notes/{name}.md", "--corpus", "team", "--json", "--profile", "team"))
    return {f["rule"] for f in r["findings"] if f["severity"] == "error"}


def test_clean_file_passes(world):
    write(world.team / "notes" / "clean.md", CLEAN)
    r = world.run("check", "notes/clean.md", "--profile", "team")
    assert r.returncode == 0, r.stdout


@pytest.mark.parametrize("key", sorted(LEAKS))
def test_each_leak_rule(world, key):
    got = rules(world, "leak", LEAKS[key])
    assert got == {key.rstrip("0123456789")} or key.rstrip("0123456789") in got, got
    r = world.run("check", "notes/leak.md", "--profile", "team")
    assert r.returncode == 1


def test_email_allowlist_and_denylist(world, tmp_path):
    write(world.team / "divan.toml", (world.team / "divan.toml").read_text() + '[check]\nallow_emails = ["*@ok.test"]\n')
    assert rules(world, "e", "mail bob@ok.test") == set()
    deny = tmp_path / "deny.txt"
    deny.write_text("# c\nProject Phoenix\nacq[u]ire-\\d+\n")
    cfg = world.cfg.read_text() + f'[check]\ndenylist_file = "{deny}"\n'
    world.cfg.write_text(cfg)
    assert rules(world, "d1", "about project phoenix") == {"denylist"}
    assert rules(world, "d2", "acquire-42") == {"denylist"}
    r = world.run("check", "notes/d1.md", "--profile", "team")
    assert "phoenix" not in r.stdout.lower()


def test_private_corpus_unchecked_for_leaks(world):
    write(world.priv / "notes" / "x.md", "see /home/alice and bob@corp.test\n")
    r = world.run("check", "--corpus", "private")
    assert r.returncode == 0


def test_required_fields_frontmatter_and_explain(world):
    write(world.team / "notes" / "nostatus.md", "---\ntitle: T\n---\nbody\n")
    write(world.team / "notes" / "bad.md", "---\ntitle: [unclosed\n---\nbody\n")
    r = jq(world.run("check", "--profile", "team", "--json", "--explain"))
    by = {(f["path"], f["rule"]) for f in r["findings"]}
    assert ("notes/nostatus.md", "required") in by
    assert ("notes/bad.md", "frontmatter") in by
    assert ("notes/nostatus.md", "multiple-collections") in by  # notes + everything
    assert {e["path"]: e["collection"] for e in r["explain"]}["notes/retry.md"] == "notes"
    assert world.run("check", "--profile", "team").returncode == 1


def test_warn_severity_does_not_fail(world):
    write(world.team / "divan.toml", '[[collections]]\nname="n"\npath="notes/*.md"\nrequired=["status"]\n')
    r = world.run("check", "--profile", "team")
    assert r.returncode == 0 and "warn:" in r.stdout


def test_path_mode_ci(tmp_path):
    import subprocess, sys
    repo = tmp_path / "r"
    write(repo / "divan.toml", "[corpus]\nshared = true\n")
    write(repo / "a.md", "mail me at x@y.test\n")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "DIVAN_CONFIG": str(tmp_path / "no.toml")}
    r = subprocess.run([sys.executable, "-m", "divan", "check", "--path", str(repo)], capture_output=True, text=True, env=env)
    assert r.returncode == 1 and "email" in r.stdout
