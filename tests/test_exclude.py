from conftest import write


def paths(world, *args):
    r = world.run("list", "--profile", "team", "--json", *args)
    assert r.returncode == 0, r.stderr
    import json
    return {e["path"] for e in json.loads(r.stdout)}


def test_nested_readme_is_an_entry_but_root_docs_are_not(world):
    write(world.team / "README.md", "---\ntitle: Root readme\n---\nx\n")
    write(world.team / "AGENTS.md", "---\ntitle: Agents\n---\nx\n")
    write(world.team / "CLAUDE.md", "---\ntitle: Claude\n---\nx\n")
    write(world.team / "CONTRIBUTING.md", "---\ntitle: Contrib\n---\nx\n")
    write(world.team / "notes" / "topic" / "README.md", "---\ntitle: Subagent hooks\n---\nBody about zxqhooks.\n")
    write(world.team / "INDEX.md", "---\ntitle: Index page\n---\nx\n")
    p = paths(world)
    assert "notes/topic/README.md" in p and "INDEX.md" in p  # no hard-coded INDEX skipping
    assert not p & {"README.md", "AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md"}
    assert "notes/topic/README.md" in world.run("find", "--profile", "team", "zxqhooks").stdout


def test_corpus_exclude_globs_and_templates(world):
    write(world.team / "INDEX.md", "# i\n")
    write(world.team / "INDEX-old.md", "# i\n")
    write(world.team / "notes" / "INDEX.md", "# i\n")
    write(world.team / "tpl" / "note.md", "---\ntitle: Template\n---\n")
    write(world.team / "tpl" / "keep.md", "---\ntitle: Keep\n---\n")
    toml = (world.team / "divan.toml").read_text()
    toml = toml.replace("shared = true", 'shared = true\nexclude = ["INDEX*.md", "**/INDEX.md"]', 1)
    toml = toml.replace('name = "notes"\npath = "notes/*.md"', 'name = "notes"\npath = "notes/*.md"\ntemplate = "tpl/note.md"', 1)
    write(world.team / "divan.toml", toml)
    p = paths(world)
    assert not {"INDEX.md", "INDEX-old.md", "notes/INDEX.md", "tpl/note.md"} & p
    assert "tpl/keep.md" in p


def test_changing_exclude_reindexes(world):
    write(world.team / "INDEX.md", "# i\n")
    assert "INDEX.md" in paths(world)
    toml = (world.team / "divan.toml").read_text()
    write(world.team / "divan.toml", toml.replace("shared = true", 'shared = true\nexclude = "INDEX.md"', 1))
    assert "INDEX.md" not in paths(world)


def test_ishoo_worktrees_are_skipped(world):
    write(world.team / ".ishoo" / "worktrees" / "DOC-1" / "notes" / "dup.md", "---\ntitle: Dup\n---\nzxqdup\n")
    assert ".ishoo/worktrees/DOC-1/notes/dup.md" not in paths(world)
    assert "zxqdup" not in world.run("find", "--profile", "team", "zxqdup").stdout
