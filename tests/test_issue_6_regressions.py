import json
import os
from pathlib import Path

import pytest

from divan import agent
from divan.config import ConfigError, _match_profile, load_context
from divan.doc import parse


@pytest.mark.parametrize("quote", ['"""', "'''"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_toml_multiline_delimiters_are_part_of_the_value(quote, newline):
    lines = [
        "+++", 'title = "Header"', f"description = {quote}", "top", "+++", "middle",
        "+++ \t", "bottom", quote, 'tags = ["kept"]', "+++  ", "# Body", "+++", "Text",
    ]
    doc = parse(newline.join(lines), "fallback.md")
    assert doc.has_frontmatter and doc.error is None
    assert doc.title == "Header" and doc.tags == "kept"
    assert doc.fm["description"].splitlines() == ["top", "+++", "middle", "+++ \t", "bottom"]
    assert doc.fm_end_line == 11
    assert doc.body == "\n" + newline.join(lines[11:])


def test_invalid_toml_keeps_its_first_boundary_and_lenient_fields():
    body = '\n# Body\n+++\ntags = ["body only"]\n'
    doc = parse('+++\ntitle = "Kept"\nbroken = [\n+++' + body, "fallback.md")
    assert doc.has_frontmatter and doc.error.startswith("frontmatter does not parse:")
    assert doc.fm == {"title": "Kept"}
    assert doc.fm_end_line == 4 and doc.body == body


def _directory_alias(alias, target):
    try:
        alias.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")


def test_symlinked_profile_selector_matches_alias_and_real_cwd_only(tmp_path, monkeypatch):
    work = tmp_path / "real"
    cwd = work / "project" / "src"
    cwd.mkdir(parents=True)
    alias = tmp_path / "work"
    _directory_alias(alias, work)
    other = tmp_path / "elsewhere"
    other.mkdir()
    team = tmp_path / "team"
    team.mkdir()
    private = tmp_path / "private"
    config = tmp_path / "config.toml"
    config.write_text(
        f'[corpora.team]\npath = {json.dumps(str(team))}\n'
        f'[corpora.private]\npath = {json.dumps(str(private))}\n'
        '[profiles.default]\ncorpora = ["private"]\n'
        '[profiles.work]\ncorpora = ["team"]\nroots = ["work/*"]\n'
    )
    seen = []
    real_resolve = Path.resolve

    def record(path, *args, **kwargs):
        seen.append(path)
        return real_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", record)
    for here in [cwd, alias / "project" / "src"]:
        ctx = load_context(config=str(config), cwd=here, env={"DIVAN_CACHE": str(tmp_path / "cache")})
        assert ctx.profile == "work"
        assert list(ctx.corpora) == ["team"]
    assert private not in seen

    profiles = {"work": {"roots": ["work/*"]}}
    assert _match_profile(profiles, other, tmp_path) is None
    assert _match_profile({"work": {"roots": ["work/project"]}}, cwd, tmp_path) == "work"
    with pytest.raises(ConfigError, match="real, work"):
        _match_profile({**profiles, "real": {"roots": ["real/*"]}}, cwd, tmp_path)


@pytest.mark.skipif(os.name == "nt", reason="Windows does not permit ? in a directory name")
def test_symlink_target_glob_characters_stay_literal(tmp_path):
    target = tmp_path / "literal?" / "repo"
    sibling = tmp_path / "literalX" / "repo"
    target.mkdir(parents=True)
    sibling.mkdir(parents=True)
    _directory_alias(tmp_path / "alias", target.parent)
    profiles = {"work": {"roots": ["alias/*"]}}
    assert _match_profile(profiles, target, tmp_path) == "work"
    assert _match_profile(profiles, sibling, tmp_path) is None


def test_agent_lookup_miss_neither_builds_nor_runs_a_bare_command(monkeypatch):
    client = agent.CLIENTS["claude"]

    def no_subprocess(*args, **kwargs):
        pytest.fail("an agent process must not start without a resolved binary")

    monkeypatch.setattr(agent, "find", lambda _: None)
    monkeypatch.setattr(agent.subprocess, "run", no_subprocess)
    monkeypatch.setattr(agent, "read_owned", lambda: {})
    assert client.cmd("plugin", "list") is None
    assert client.installed() is None
    [row] = agent.plan(False, ["claude"])
    assert not row["detected"] and row["action"] == "skip"
    assert row["commands"] == []


def test_agent_uses_only_the_resolved_path(tmp_path, monkeypatch):
    binary = str(tmp_path / "bin" / "agent")
    monkeypatch.setattr(agent, "find", lambda _: binary)
    assert agent.CLIENTS["claude"].cmd("plugin", "list") == [binary, "plugin", "list"]
