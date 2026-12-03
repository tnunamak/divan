import subprocess
import sys
import sqlite3
import time

from conftest import jq, write


def test_zero_config_repo(tmp_path):
    repo = tmp_path / "solo"
    write(repo / "a" / "one.md", "---\ntitle: Porter stemming works\n---\nrunning runners\n")
    write(repo / "README.md", "running readme\n")
    env = {"HOME": str(tmp_path), "DIVAN_CONFIG": str(tmp_path / "none.toml"), "DIVAN_CACHE": str(tmp_path / "c"), "PATH": "/usr/bin:/bin"}
    r = subprocess.run([sys.executable, "-m", "divan", "find", "run", "--path", str(repo)],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert "solo:a/one.md" in r.stdout and "README" not in r.stdout
    r = subprocess.run([sys.executable, "-m", "divan", "check", "--path", str(repo)],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0 and "0 error" in r.stdout


def test_find_features(world):
    write(world.team / "divan.toml", '''[corpus]
shared = true
[[collections]]
name = "hidden"
path = "notes/other.md"
search = false
weight = 2
[[collections]]
name = "notes"
path = "notes/*.md"
''')
    write(world.team / "notes" / "other.md", "---\ntitle: Hidden retry\n---\nretry\n")
    r = jq(world.run("find", "retry", "--profile", "team", "--json"))
    assert [h["path"] for h in r["corpora"][0]["hits"]] == ["notes/retry.md"]
    r = jq(world.run("find", "retry", "--profile", "team", "--json", "--all"))
    assert {h["path"] for h in r["corpora"][0]["hits"]} == {"notes/retry.md", "notes/other.md"}
    r = jq(world.run("find", "retry", "--profile", "team", "--json", "--collection", "hidden"))
    assert [h["path"] for h in r["corpora"][0]["hits"]] == ["notes/other.md"]
    # weak fallback: any-word match
    r = jq(world.run("find", "retry", "zzzmissing", "--profile", "team", "--json"))
    assert r["corpora"][0]["weak"] and r["corpora"][0]["hits"]


def test_title_fallbacks_and_yaml12(world):
    write(world.team / "notes" / "t1.md", "# Heading title\nbody\n")
    write(world.team / "notes" / "t2.md", "no heading here\n")
    write(world.team / "notes" / "t3.md", "---\nstatus: no\n---\nbody\n")
    rows = {e["path"]: e for e in jq(world.run("list", "--profile", "team", "--json", "--fields", "status"))}
    assert rows["notes/t1.md"]["title"] == "Heading title"
    assert rows["notes/t2.md"]["title"] == "t2"
    assert rows["notes/t3.md"]["status"] == "no"  # not False
    only = jq(world.run("list", "--profile", "team", "--json", "--where", "status=draft"))
    assert [e["path"] for e in only] == ["notes/retry.md"]


def test_incremental_update_and_delete(world):
    world.run("find", "retry", "--profile", "team")
    p = world.team / "notes" / "retry.md"
    p.write_text("---\ntitle: Changed zebra\n---\nzebra\n")
    assert "notes/retry.md" in world.run("find", "zebra", "--profile", "team").stdout
    p.unlink()
    assert "no match" in world.run("find", "zebra", "--profile", "team").stdout


def test_new_writes_and_refuses_overwrite(world):
    write(world.team / "divan.toml", '''[[collections]]
name = "findings"
path = "findings/*/*.md"
template = "t.md"
''')
    write(world.team / "t.md", "---\ntitle: {{title}}\ndate: {{date}}\nstatus: draft\n---\n# {{title}}\n")
    r = world.run("new", "--title", "A Good Find!", "--collection", "findings", "--dir", "alice", "--profile", "team")
    assert r.returncode == 0, r.stderr
    f = world.team / "findings" / "alice" / "a-good-find.md"
    assert r.stdout.strip() == str(f) and "title: A Good Find!" in f.read_text()
    again = world.run("new", "--title", "A Good Find!", "--collection", "findings", "--dir", "alice", "--profile", "team")
    assert again.returncode == 2 and "overwrite" in again.stderr
    assert world.run("new", "--title", "x", "--dir", "../out", "--profile", "team").returncode == 2
    # default corpus is the profile's write corpus; minimal frontmatter
    r = world.run("new", "--title", "Plain one")
    assert (world.priv / "plain-one.md").read_text().startswith('---\ntitle: "Plain one"')


def test_concurrent_new_keeps_both_and_consistent_index(world):
    world.run("find", "retry", "--profile", "team")  # build index
    procs = [subprocess.Popen([sys.executable, "-m", "divan", "new", "--title", t, "--dir", "c",
                               "--profile", "team"], env=world.env, stdout=subprocess.PIPE, text=True)
             for t in ("Alpha entry", "Beta entry", "Gamma entry", "Delta entry")]
    outs = [p.communicate()[0].strip() for p in procs]
    assert all(p.returncode == 0 for p in procs)
    assert all((world.team / "c").joinpath(f"{t}.md").exists() for t in
               ("alpha-entry", "beta-entry", "gamma-entry", "delta-entry")), outs
    db = sqlite3.connect(next(world.cache.glob("team-*.sqlite")))
    paths = {r[0] for r in db.execute("SELECT path FROM meta")}
    assert {f"c/{t}.md" for t in ("alpha-entry", "beta-entry", "gamma-entry", "delta-entry")} <= paths
    assert db.execute("SELECT count(*) FROM meta").fetchone()[0] == db.execute("SELECT count(*) FROM fts").fetchone()[0]
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    out = world.run("find", "entry", "--profile", "team", "--json")
    assert len(jq(out)["corpora"][0]["hits"]) == 4


def test_skill_command_prints_the_packaged_skill(tmp_path):
    import subprocess, sys
    from pathlib import Path
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "DIVAN_CONFIG": str(tmp_path / "none.toml")}
    r = subprocess.run([sys.executable, "-m", "divan", "skill"], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr  # works with no config at all
    assert r.stdout.startswith("---\nname: divan\n")
    assert r.stdout == (Path(__file__).parent.parent / "skills" / "divan" / "SKILL.md").read_text()


WORK_TOML = '''[[collections]]
name = "work"
path = "*/????-??-??-*/TAKEAWAYS.md"
template = "t.md"
dir = "{author}/{date}-{slug}"
filename = "TAKEAWAYS.md"
'''


def test_new_with_filename_and_dir_pattern(world):
    import datetime
    write(world.team / "divan.toml", WORK_TOML)
    write(world.team / "t.md", "---\ntitle: {{title}}\ndate: {{date}}\nauthor: {{author}}\n---\n# {{title}}\n")
    r = world.run("new", "--collection", "work", "--title", "Fix The Thing", "--var", "author=alice", "--profile", "team")
    assert r.returncode == 0, r.stderr
    d = datetime.date.today().isoformat()
    f = world.team / "alice" / f"{d}-fix-the-thing" / "TAKEAWAYS.md"
    assert r.stdout.strip() == str(f) and "does not match" not in r.stderr
    assert f.read_text().startswith(f"---\ntitle: Fix The Thing\ndate: {d}\nauthor: alice\n---")
    # refuses to overwrite
    assert world.run("new", "--collection", "work", "--title", "Fix The Thing", "--var", "author=alice",
                     "--profile", "team").returncode == 2
    # the new file resolves to the collection
    out = world.run("check", str(f), "--explain", "--profile", "team").stdout
    assert "-> work" in out


def test_new_vars_from_user_config_and_errors(world):
    write(world.team / "divan.toml", WORK_TOML)
    write(world.team / "t.md", "{{title}}\n")
    r = world.run("new", "--collection", "work", "--title", "No Author", "--profile", "team")
    assert r.returncode == 2 and "{author}" in r.stderr and "--var" in r.stderr
    world.cfg.write_text(world.cfg.read_text() + '\n[vars]\nauthor = "bob"\n')
    r = world.run("new", "--collection", "work", "--title", "Has Author", "--profile", "team")
    assert r.returncode == 0 and "/bob/" in r.stdout
    r = world.run("new", "--collection", "work", "--title", "Evil", "--var", "author=../x", "--profile", "team")
    assert r.returncode == 2
    # --dir replaces the pattern; default filename stays {slug}.md when a collection sets none
    write(world.team / "divan.toml", '[[collections]]\nname="plain"\npath="p/*.md"\n')
    r = world.run("new", "--collection", "plain", "--title", "Hello", "--profile", "team")
    assert r.stdout.strip() == str(world.team / "p" / "hello.md")


def test_find_matches_frontmatter_summary(world):
    from conftest import write
    write(world.team / "research" / "s.md",
          "---\ntitle: Plain title\nsummary: zanzibar cgroup measurements\n---\nbody text\n")
    r = world.run("find", "--profile", "team", "zanzibar")
    assert r.returncode == 0, r.stderr
    assert "s.md" in r.stdout


def test_toml_frontmatter_and_superseded_hiding(world):
    write(world.team / "decisions" / "DEC-01.md",
          '+++\nid = "DEC-01"\ntitle = "Old billing choice"\nstatus = "superseded"\nsuperseded_by = ["DEC-02"]\narea = "billing"\n+++\n\nOld zxqbilling plan.\n')
    write(world.team / "decisions" / "DEC-02.md",
          '+++\nid = "DEC-02"\ntitle = "Current billing choice"\nstatus = "accepted"\narea = "billing"\n+++\n\nCurrent zxqbilling plan.\n')
    r = world.run("find", "zxqbilling", "--profile", "team")
    assert r.returncode == 0, r.stderr
    assert "DEC-02.md" in r.stdout and "Current billing choice" in r.stdout
    assert "DEC-01.md" not in r.stdout
    r_all = world.run("find", "zxqbilling", "--profile", "team", "--all")
    assert "DEC-01.md" in r_all.stdout and "DEC-02.md" in r_all.stdout


def test_broken_toml_frontmatter_still_hides_superseded(world):
    write(world.team / "decisions" / "DEC-03.md",
          '+++\ntitle = "Broken old choice"\nstatus = "superseded"\nbad = [\n+++\n\nOld zxqbroken plan.\n')
    assert "DEC-03.md" not in world.run("find", "zxqbroken", "--profile", "team").stdout
    assert "Broken old choice" in world.run("find", "zxqbroken", "--profile", "team", "--all").stdout
    write(world.team / "decisions" / "DEC-04.md",
          '+++\ntitle = "Live choice"\nstatus = "accepted" # still current\nbad = [\n'
          '[example]\nstatus = "deprecated"\n+++\n\nLive zxqbroken plan.\n')
    assert "Live choice" in world.run("find", "zxqbroken", "--profile", "team").stdout
