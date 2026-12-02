import json

import pytest
from conftest import jq, minimal_env, write

CLEAN = "---\ntitle: Clean\nstatus: draft\n---\nNothing sensitive; see https://example.com/home/x and team:notes/retry.md.\n"

LEAKS = {
    "local-path": "see /home/alice/code/x",
    "local-path2": "see ~/code/x",
    "local-path3": "at /Users/bob/dev",
    "local-path4": r"at C:\Users\alice\code\x",
    "local-path5": "at C:/Users/bob/dev",
    "private-ip": "host 192.168.1.20 is up",
    "private-ip2": "host 10.0.3.4 is up",
    "private-ip3": "host 172.20.0.9 is up",
    "email": "mail bob@corp.io now",
    "secret": "-----BEGIN RSA PRIVATE KEY-----",
    "secret2": "token ghp_" + "a" * 36,
    "secret3": "key AKIA" + "A" * 16,
    "secret4": "xoxb-1234567890-abcdefghij",
    "secret5": "sk-" + "a1" * 15,
    "secret6": "password=aZ3kQ9xT7mW2vB8nL5pR4s",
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
    t = world.team / "divan.toml"
    t.write_text(t.read_text().replace("[check]\n", '[check]\nallow_emails = ["*@ok.io"]\n'))
    assert rules(world, "e", "mail bob@ok.io") == set()
    deny = tmp_path / "deny.txt"
    deny.write_text("# c\nProject Phoenix\nacq[u]ire-\\d+\n")
    cfg = world.cfg.read_text() + f'[check]\ndenylist_file = {json.dumps(str(deny))}\n'
    world.cfg.write_text(cfg)
    assert rules(world, "d1", "about project phoenix") == {"denylist"}
    assert rules(world, "d2", "acquire-42") == {"denylist"}
    r = world.run("check", "notes/d1.md", "--profile", "team")
    assert "phoenix" not in r.stdout.lower()


def test_private_corpus_unchecked_for_leaks(world):
    write(world.priv / "notes" / "x.md", "see /home/alice and bob@corp.io\n")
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
    write(repo / "a.md", "mail me at x@y.io\n")
    env = minimal_env(tmp_path, DIVAN_CONFIG=str(tmp_path / "no.toml"))
    r = subprocess.run([sys.executable, "-m", "divan", "check", "--path", str(repo)], capture_output=True, text=True, env=env)
    assert r.returncode == 1 and "email" in r.stdout


def test_directories_expand_recursively(world):
    write(world.team / "deep" / "er" / "bad.md", "---\ntitle: B\n---\nmail bob@corp.io\n")
    r = jq(world.run("check", "deep", "--profile", "team", "--json"))
    assert [f["path"] for f in r["findings"] if f["rule"] == "email"] == ["deep/er/bad.md"]
    assert "Is a directory" not in world.run("check", "deep", "--profile", "team").stderr


def test_email_ignores_versions_and_allows_reserved(world):
    body = ("ethers@6.17.0 v2@v2.6.0 upload-artifact@v4.6.2 pele@1.9.0 "
            "a@example.com b@x.example.org c@host.test d@foo.invalid e@bar.example")
    assert rules(world, "ver", body) == set()
    assert rules(world, "real", "bob@corp.io") == {"email"}


def sev(world, name, body, *extra):
    write(world.team / "notes" / f"{name}.md", f"---\ntitle: T\nstatus: draft\n---\n{body}\n")
    r = jq(world.run("check", f"notes/{name}.md", "--json", "--profile", "team", *extra))
    return {f["rule"]: f["severity"] for f in r["findings"] if f["rule"] != "multiple-collections"}


def test_local_path_and_ip_default_to_warn_and_are_configurable(world):
    t = world.team / "divan.toml"
    t.write_text(t.read_text().replace('local-path = "error"\nprivate-ip = "error"\n', ""))
    got = sev(world, "g", "see ~/.claude and /home/agent and 192.168.1.1")
    assert got == {"local-path": "warn", "private-ip": "warn"}
    assert world.run("check", "notes/g.md", "--profile", "team").returncode == 0
    t.write_text(t.read_text() + 'private-ip = "off"\nlocal-path = "error"\n')
    assert sev(world, "g2", "see ~/.claude and 192.168.1.1") == {"local-path": "error"}


def test_denylist_hit_on_path_stays_error(world, tmp_path):
    t = world.team / "divan.toml"
    t.write_text(t.read_text().replace('local-path = "error"\nprivate-ip = "error"\n', ""))
    deny = tmp_path / "d.txt"
    deny.write_text("/home/realuser\n")
    world.cfg.write_text(world.cfg.read_text() + f'[check]\ndenylist_file = {json.dumps(str(deny))}\n')
    got = sev(world, "dn", "see /home/realuser/x")
    assert got["denylist"] == "error" and got["local-path"] == "warn"
    assert world.run("check", "notes/dn.md", "--profile", "team").returncode == 1


def test_corpus_link_only_for_known_corpora(world, tmp_path):
    body = "commit c742dd6:src/a.md and tg:chat/x.md and https://x.io/a.md"
    assert rules(world, "h", body) == set()
    # corpus configured in the active profile and not shared: flagged
    r = jq(world.run("check", "notes/h.md", "--json", "--profile", "default", "--corpus", "team"))
    assert r["errors"] == 0
    write(world.team / "notes" / "l.md", "---\ntitle: T\nstatus: draft\n---\nsee private:notes/x.md\n")
    r = jq(world.run("check", "notes/l.md", "--json", "--profile", "default", "--corpus", "team"))
    assert {f["rule"] for f in r["findings"] if f["severity"] == "error"} == {"private-corpus-link"}


def test_private_corpora_list_in_path_mode(tmp_path):
    import subprocess, sys
    repo = tmp_path / "r"
    write(repo / "divan.toml", '[corpus]\nshared = true\n[check]\nprivate_corpora = ["mine"]\n')
    write(repo / "a.md", "see mine:notes/x.md and other:notes/x.md and abc123:y.md\n")
    env = minimal_env(tmp_path, DIVAN_CONFIG=str(tmp_path / "no.toml"))
    r = subprocess.run([sys.executable, "-m", "divan", "check", "--path", str(repo), "--json"],
                       capture_output=True, text=True, env=env)
    msgs = [f["message"] for f in json.loads(r.stdout)["findings"]]
    assert len(msgs) == 1 and "'mine'" in msgs[0]


def test_secret_detection_is_high_confidence(world):
    prose = "set USERNAME=my-real-username and PASSWORD=your-password-here, token=abc, password=hunter2"
    assert rules(world, "p", prose) == set()
    assert rules(world, "p2", "password=changeme-changeme-123456") == set()
    assert rules(world, "p3", "token=aZ3kQ9xT7mW2vB8nL5pR4s") == {"secret"}
    assert rules(world, "p4", "password=hunter2hunter2hunter2") == set()  # low entropy
    assert rules(world, "p6", "PASSWORD=supersecretp@55w0rd") == set()
    assert rules(world, "p5", "see sk-learn-pipeline-docs-for-details") == set()
