"""[agent] settings: each one, env precedence, `divan agent config|set`, and set preserving the file."""
import json
import tomllib

import pytest

from divan import hooks, settings
from divan.config import ConfigError

CFG_ENV = "DIVAN_CONFIG"


@pytest.fixture(autouse=True)
def box(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv(CFG_ENV, str(tmp_path / "config.toml"))
    monkeypatch.setenv("DIVAN_CACHE", str(tmp_path / "cache"))
    monkeypatch.delenv("DIVAN_AGENT", raising=False)
    return tmp_path


def cfg(box, text):
    (box / "config.toml").write_text(text)


def go(agent, event, sid="s", **kw):
    if agent == "antigravity":
        d = {"conversationId": sid, "hookEventName": event, **kw}
    else:
        d = {"session_id": sid, "hook_event_name": event, **kw}
    return hooks.run(agent, event, json.dumps(d))


WEB = {"claude": dict(tool_name="WebSearch", tool_input={"query": "x"}),
       "codex": dict(tool_name="WebSearch", tool_input={"query": "x"}),
       "antigravity": dict(toolCall={"name": "search_web", "args": {"query": "x"}})}
FIND = {"claude": dict(tool_name="Bash", tool_input={"command": "divan find x"}, tool_response={}),
        "codex": dict(tool_name="Bash", tool_input={"command": "divan find x"}, tool_response={}),
        "antigravity": dict(toolCall={"name": "run_command", "args": {"CommandLine": "divan find x"}})}


def test_defaults_are_the_strong_ones():
    v = settings.values()
    assert v == {"enabled": True, "session_note": True, "search_first": "deny-once", "capture_reminder": True,
                 "compact_reminder": True, "stop_gate": "block-once", "gate_headless": False, "note_extra": "",
                 "auto_pull": True}


def test_enabled_false_silences_every_event(box):
    cfg(box, "[agent]\nenabled = false\n")
    for ev in hooks.HANDLERS:
        assert go("claude", ev, **WEB["claude"]) is None


def test_env_off_beats_config(box, monkeypatch):
    cfg(box, "[agent]\nenabled = true\n")
    monkeypatch.setenv("DIVAN_AGENT", "off")
    assert go("claude", "PreToolUse", **WEB["claude"]) is None
    assert go("claude", "SessionStart") is None
    eff = settings.effective()
    assert eff["enabled"] == (False, "env DIVAN_AGENT")
    monkeypatch.setenv("DIVAN_AGENT", "on")  # anything but off leaves it alone
    assert go("claude", "SessionStart") is not None


def test_session_note_off_and_extra(box):
    cfg(box, '[agent]\nsession_note = false\n')
    assert go("claude", "SessionStart") is None
    (box / "team-rule.md").write_text("Ask #kb before adding a new collection.\n")
    cfg(box, '[agent]\nnote_extra = "team-rule.md"\n')  # path relative to the config folder
    text = go("claude", "SessionStart")["hookSpecificOutput"]["additionalContext"]
    assert "Ask #kb before adding a new collection." in text
    cfg(box, '[agent]\nnote_extra = "Prefer primary sources."\n')  # literal text
    text = go("codex", "SessionStart")["hookSpecificOutput"]["additionalContext"]
    assert text.rstrip().endswith("Prefer primary sources.")


@pytest.mark.parametrize("agent", hooks.AGENTS)
def test_search_first_modes(box, agent):
    out = go(agent, "PreToolUse", sid="a", **WEB[agent])
    assert "permissionDecision" in json.dumps(out) or out["decision"] == "deny"
    assert "divan agent set search_first remind (or off)" in json.dumps(out)
    cfg(box, '[agent]\nsearch_first = "remind"\n')
    out = go(agent, "PreToolUse", sid="b", **WEB[agent])
    assert "deny" not in json.dumps(out) and "divan find" in json.dumps(out)
    assert "divan agent set search_first off" in json.dumps(out)
    assert go(agent, "PreToolUse", sid="b", **WEB[agent]) is None  # once
    cfg(box, '[agent]\nsearch_first = "off"\n')
    assert go(agent, "PreToolUse", sid="c", **WEB[agent]) is None


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_capture_and_compact_reminders_toggle(box, agent):
    out = go(agent, "PostToolUse", sid="a", **WEB[agent])
    assert "capture_reminder off" in json.dumps(out)
    assert "divan new" in json.dumps(go(agent, "PreCompact", sid="a"))
    cfg(box, "[agent]\ncapture_reminder = false\ncompact_reminder = false\n")
    assert go(agent, "PostToolUse", sid="b", **WEB[agent]) is None
    assert go(agent, "PreCompact", sid="b") is None


@pytest.mark.parametrize("agent", hooks.AGENTS)
def test_stop_gate_modes(box, agent):
    go(agent, "PostToolUse", sid="a", **WEB[agent])
    out = go(agent, "Stop", sid="a")
    assert out["decision"] == ("continue" if agent == "antigravity" else "block")
    assert "divan agent set stop_gate remind (or off)" in out["reason"]
    assert go(agent, "Stop", sid="a") is None  # once
    cfg(box, '[agent]\nstop_gate = "remind"\n')
    go(agent, "PostToolUse", sid="b", **WEB[agent])
    out = go(agent, "Stop", sid="b")
    if agent == "antigravity":
        assert out is None  # no non-blocking channel in Antigravity
    else:
        assert "decision" not in out and "stop_gate off" in out["systemMessage"]
    cfg(box, '[agent]\nstop_gate = "off"\n')
    go(agent, "PostToolUse", sid="c", **WEB[agent])
    assert go(agent, "Stop", sid="c") is None


def test_invalid_config_value_falls_back_and_is_reported(box):
    cfg(box, '[agent]\nsearch_first = "maybe"\nenabled = "yes"\n')
    eff = settings.effective()
    assert eff["search_first"] == ("deny-once", "config (invalid, ignored)")
    assert eff["enabled"][0] is True
    assert go("claude", "PreToolUse", **WEB["claude"]) is not None  # hooks keep working


def test_broken_config_file_never_breaks_a_hook(box):
    cfg(box, "[agent\nnot toml")
    assert go("claude", "SessionStart") is not None


# ---- antigravity shim ------------------------------------------------------

def test_antigravity_events_and_output_shapes(box):
    out = go("antigravity", "SessionStart")
    assert out["injectSteps"][0]["systemMessage"]["systemMessage"].startswith("divan knowledge base")
    out = go("antigravity", "PreToolUse", **WEB["antigravity"])
    assert out["decision"] == "deny" and "divan find" in out["reason"]
    assert go("antigravity", "PostToolUse", sid="x", **FIND["antigravity"]) is None
    assert go("antigravity", "PreToolUse", sid="x", **WEB["antigravity"]) is None  # found -> allowed
    # read_url_content is research too; Stop gate uses continuationActive as its loop guard
    go("antigravity", "PostToolUse", sid="y", toolCall={"name": "read_url_content", "args": {}})
    assert go("antigravity", "Stop", sid="y", continuationActive=True) is None
    assert go("antigravity", "Stop", sid="y")["decision"] == "continue"
    # a failed tool call does not count
    go("antigravity", "PostToolUse", sid="z", error="exit status 1", **FIND["antigravity"])
    assert go("antigravity", "PreToolUse", sid="z", **WEB["antigravity"])["decision"] == "deny"


def test_antigravity_cli_always_prints_a_json_object(box, tmp_path):
    import os, subprocess, sys
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path / "state"), "DIVAN_CONFIG": str(box / "config.toml")}
    def call(event, payload):
        r = subprocess.run([sys.executable, "-m", "divan", "hook", "antigravity", event], env=env,
                           input=json.dumps(payload), capture_output=True, text=True)
        assert r.returncode == 0
        return json.loads(r.stdout)
    assert call("Stop", {"conversationId": "q"}) == {}
    assert call("PreToolUse", {"conversationId": "q", "toolCall": {"name": "view_file", "args": {}}}) == {"decision": "allow"}


# ---- agent config / set ----------------------------------------------------

def test_config_command_shows_values_and_sources(box):
    import os, subprocess, sys
    env = {**os.environ, CFG_ENV: str(box / "config.toml"), "DIVAN_CACHE": str(box / "cache")}
    env.pop("DIVAN_AGENT", None)
    cfg(box, '[agent]\nsearch_first = "remind"\n')
    r = subprocess.run([sys.executable, "-m", "divan", "agent", "config", "--json"], env=env, capture_output=True, text=True)
    d = json.loads(r.stdout)["settings"]
    assert d["search_first"] == {"value": "remind", "source": "config"}
    assert d["stop_gate"] == {"value": "block-once", "source": "default"}
    r = subprocess.run([sys.executable, "-m", "divan", "agent", "config"], env={**env, "DIVAN_AGENT": "off"},
                       capture_output=True, text=True)
    assert "env DIVAN_AGENT" in r.stdout and "search_first" in r.stdout


ORIGINAL = '''# my config
[corpora.notes]
path = "/x"   # where

[agent]
# keep this comment
search_first = "deny-once"   # strong
stop_gate = "off"

[profiles.default]
corpora = ["notes"]
'''


def test_set_preserves_file_and_replaces_in_place(box):
    cfg(box, ORIGINAL)
    settings.set_value("search_first", "remind")
    new = (box / "config.toml").read_text()
    assert new == ORIGINAL.replace('search_first = "deny-once"   # strong', 'search_first = "remind"   # strong')
    settings.set_value("capture_reminder", "off")  # new key goes into the existing table
    new = (box / "config.toml").read_text()
    assert "# keep this comment" in new and "# my config" in new and "# where" in new
    d = tomllib.loads(new)
    assert d["agent"] == {"search_first": "remind", "stop_gate": "off", "capture_reminder": False}
    assert d["profiles"]["default"]["corpora"] == ["notes"]


def test_set_creates_file_and_table(box):
    settings.set_value("stop_gate", "remind")
    assert tomllib.loads((box / "config.toml").read_text()) == {"agent": {"stop_gate": "remind"}}
    cfg(box, '[corpora.n]\npath = "/x"')  # no trailing newline, no [agent]
    settings.set_value("enabled", "off")
    d = tomllib.loads((box / "config.toml").read_text())
    assert d["agent"] == {"enabled": False} and d["corpora"]["n"]["path"] == "/x"


def test_set_text_value_with_quotes_and_validation(box):
    settings.set_value("note_extra", 'Say "hi" #kb')
    assert tomllib.loads((box / "config.toml").read_text())["agent"]["note_extra"] == 'Say "hi" #kb'
    settings.set_value("note_extra", "second")  # replaces, does not duplicate
    assert (box / "config.toml").read_text().count("note_extra") == 1
    for k, v in [("search_first", "sometimes"), ("enabled", "maybe"), ("nope", "x")]:
        with pytest.raises(ConfigError):
            settings.set_value(k, v)


def test_set_refuses_a_broken_config(box):
    cfg(box, "[agent\nbroken")
    with pytest.raises(ConfigError):
        settings.set_value("enabled", "off")
    assert (box / "config.toml").read_text() == "[agent\nbroken"


def test_set_via_cli(box):
    import os, subprocess, sys
    env = {**os.environ, CFG_ENV: str(box / "config.toml")}
    r = subprocess.run([sys.executable, "-m", "divan", "agent", "set", "stop_gate", "remind"], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0 and "stop_gate = remind" in r.stdout
    r = subprocess.run([sys.executable, "-m", "divan", "agent", "set", "stop_gate", "bad"], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 2 and "block-once" in r.stderr


def test_write_checked_refuses_when_file_changed_since_it_was_read(tmp_path):
    from divan.config import ConfigError
    from divan.tomledit import locked, set_key, write_checked
    cfg = tmp_path / "config.toml"
    cfg.write_text("[agent]\nenabled = true\n")
    original = cfg.read_text()
    a = set_key(original, "agent", "stop_gate", '"off"')
    b = set_key(original, "agent", "search_first", '"off"')
    with locked(cfg):
        write_checked(cfg, original, a, {"agent": {"enabled": True, "stop_gate": "off"}})
        with pytest.raises(ConfigError, match="changed while"):
            write_checked(cfg, original, b, {"agent": {"enabled": True, "search_first": "off"}})
    assert "stop_gate" in cfg.read_text() and "search_first" not in cfg.read_text()


def test_racing_processes_all_keep_their_edits(tmp_path):
    import os, subprocess, sys
    cfg = tmp_path / "config.toml"
    cfg.write_text("# mine\n[agent]\nenabled = true\n")
    env = dict(os.environ, DIVAN_CONFIG=str(cfg))
    sets = [("stop_gate", "off"), ("search_first", "remind"), ("capture_reminder", "off"),
            ("compact_reminder", "off"), ("session_note", "off"), ("note_extra", "hello")]
    ps = [subprocess.Popen([sys.executable, "-m", "divan", "agent", "set", k, v], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE) for k, v in sets]
    assert all(p.wait() == 0 for p in ps)
    got = tomllib.loads(cfg.read_text())["agent"]
    assert {k: got[k] for k, _ in sets} == {"stop_gate": "off", "search_first": "remind",
                                            "capture_reminder": False, "compact_reminder": False,
                                            "session_note": False, "note_extra": "hello"}
    assert cfg.read_text().startswith("# mine\n")


def _stop_after_research(box, monkeypatch, entry, sid):
    if entry is None:
        monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entry)
    go("claude", "PostToolUse", sid=sid, **WEB["claude"])
    return go("claude", "Stop", sid=sid)


def test_headless_claude_stop_is_silent_by_default(box, monkeypatch):
    assert _stop_after_research(box, monkeypatch, "sdk-cli", "h1") is None


def test_headless_stop_blocks_once_when_gate_headless_is_on(box, monkeypatch):
    cfg(box, "[agent]\ngate_headless = true\n")
    assert _stop_after_research(box, monkeypatch, "sdk-cli", "h2")["decision"] == "block"
    assert go("claude", "Stop", sid="h2") is None


@pytest.mark.parametrize("entry", ["cli", "t3-code", "weird", None])
def test_interactive_or_unknown_entrypoints_still_block_once(box, monkeypatch, entry):
    assert _stop_after_research(box, monkeypatch, entry, "i-" + str(entry))["decision"] == "block"


def test_headless_still_gets_search_first_and_capture_reminder(box, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "sdk-ts")
    out = go("claude", "PreToolUse", sid="h3", **WEB["claude"])
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    go("claude", "PostToolUse", sid="h3", **WEB["claude"])
    assert go("claude", "Stop", sid="h3") is None


def test_gate_headless_shows_in_config_and_is_settable(box):
    assert settings.values()["gate_headless"] is False
    settings.set_value("gate_headless", "on")
    assert settings.values()["gate_headless"] is True


def test_set_keeps_a_symlinked_config_linked(box, tmp_path):
    # A config managed by stow is a symlink into a dotfiles repo; editing it must
    # change the target and leave the link in place.
    real = tmp_path / "dotfiles" / "config.toml"
    real.parent.mkdir()
    real.write_text("[agent]\nstop_gate = \"block-once\"\n")
    link = box / "config.toml"
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(real)
    settings.set_value("stop_gate", "remind")
    assert link.is_symlink() and link.resolve() == real.resolve()
    assert 'stop_gate = "remind"' in real.read_text()
    assert not list(box.glob("config.toml.*")), "no lock or temp file beside the link"


@pytest.mark.parametrize("kind", ["dangling", "loop"])
def test_set_refuses_a_broken_config_link(box, tmp_path, kind):
    link = box / "config.toml"
    if link.exists() or link.is_symlink():
        link.unlink()
    missing = tmp_path / "gone" / "config.toml"
    if kind == "dangling":
        link.symlink_to(missing)
    else:
        link.symlink_to(link)
    with pytest.raises(ConfigError):
        settings.set_value("stop_gate", "remind")
    assert not missing.parent.exists(), "no target tree created"
    assert not list(box.glob("config.toml.*")) and not list(tmp_path.glob("gone*")), "no sidecar created"
