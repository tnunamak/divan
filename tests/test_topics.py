import json


def test_topics_listing(world):
    from conftest import write
    write(world.team / "research" / "a.md", "---\ntitle: Alpha caching\ntags: [cache, speed]\n---\nx\n")
    write(world.team / "research" / "b.md", "---\ntitle: Beta\ntags: [cache, queue]\n---\nx\n")
    write(world.team / "research" / "c.md", "---\ntitle: Gamma\ntags: cache, extra\n---\nx\n")
    write(world.team / "INDEX.md", "# index\n")
    r = world.run("list", "--profile", "team", "--topics")
    assert r.returncode == 0, r.stderr
    lines = {l.split(" | ")[0]: l for l in r.stdout.splitlines()}
    assert lines["team:research"] == "team:research | 3 entries | cache, extra, queue"
    assert "team:notes" in lines  # fallback to title words: 'team retry guide'
    assert "INDEX" not in r.stdout  # INDEX.md is never indexed or required
    rows = json.loads(world.run("list", "--profile", "team", "--topics", "--json").stdout)
    assert {"corpus": "team", "folder": "research", "entries": 3, "keywords": ["cache", "extra", "queue"]} in rows
