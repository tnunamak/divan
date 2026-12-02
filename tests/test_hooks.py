"""divan hook: fixture payloads per agent and event, and the CLI contract (exit 0, JSON out)."""
import json
import os
import subprocess
import sys
import time

import pytest

from divan import hooks

AGENTS = ["claude", "codex"]


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("DIVAN_CONFIG", str(tmp_path / "cfg" / "config.toml"))
    monkeypatch.setenv("DIVAN_CACHE", str(tmp_path / "cache"))
    monkeypatch.delenv("DIVAN_PROFILE", raising=False)
    return tmp_path


def payload(event, sid="s1", **kw):
    base = {"session_id": sid, "hook_event_name": event, "cwd": "/work", "transcript_path": ""}
    base.update(kw)
    return json.dumps(base)


def go(agent, event, **kw):
    return hooks.run(agent, event, payload(event, **kw))


def web(agent):  # PreToolUse/PostToolUse payload for a web research call
    return dict(tool_name="WebSearch", tool_input={"query": "x"})


def bash(cmd, code=0, agent="claude"):
    if agent == "claude":
        resp = {"stdout": "", "stderr": "", "interrupted": False}
        if code:
            resp["is_error"] = True
    else:
        resp = json.dumps({"output": "", "metadata": {"exit_code": code}})
    return dict(tool_name="Bash", tool_input={"command": cmd}, tool_response=resp)


@pytest.mark.parametrize("agent", AGENTS)
def test_session_start_short_rule(agent):
    out = go(agent, "SessionStart")
    hso = out["hookSpecificOutput"]
    assert hso["hookEventName"] == "SessionStart"
    text = hso["additionalContext"]
    assert len(text.splitlines()) <= 8
    assert "divan find" in text and "divan new" in text and "divan land" in text


def test_session_start_lists_corpora_and_guide(state):
    (state / "cfg").mkdir(parents=True)
    kb = state / "kb"
    kb.mkdir()
    (state / "cfg" / "config.toml").write_text(
        f'[corpora.notes]\npath = "{kb}"\n[profiles.default]\ncorpora = ["notes"]\nwrite = "notes"\n')
    text = go("claude", "SessionStart")["hookSpecificOutput"]["additionalContext"]
    assert "notes (write)" in text and "divan guide" in text


@pytest.mark.parametrize("agent", AGENTS)
def test_web_call_denied_once_then_allowed(agent):
    out = go(agent, "PreToolUse", **web(agent))
    h = out["hookSpecificOutput"]
    assert h["permissionDecision"] == "deny"
    assert "divan find" in h["permissionDecisionReason"]
    assert go(agent, "PreToolUse", **web(agent)) is None


@pytest.mark.parametrize("agent", AGENTS)
def test_web_call_allowed_after_find(agent):
    assert go(agent, "PostToolUse", **bash('divan find "x"', agent=agent)) is None
    assert go(agent, "PreToolUse", **web(agent)) is None


@pytest.mark.parametrize("agent", AGENTS)
def test_failed_find_does_not_count(agent):
    go(agent, "PostToolUse", **bash("divan find x", code=2, agent=agent))
    assert go(agent, "PreToolUse", **web(agent)) is not None


def test_non_web_tools_never_denied():
    assert go("claude", "PreToolUse", tool_name="Bash", tool_input={"command": "ls"}) is None
    assert go("codex", "PreToolUse", tool_name="apply_patch", tool_input={}) is None


@pytest.mark.parametrize("agent", AGENTS)
def test_research_reminder_once(agent):
    first = go(agent, "PostToolUse", **web(agent))
    assert "divan new" in first["hookSpecificOutput"]["additionalContext"]
    assert go(agent, "PostToolUse", **web(agent)) is None


@pytest.mark.parametrize("agent", AGENTS)
def test_stop_blocks_once_after_research(agent):
    go(agent, "PostToolUse", **web(agent))
    out = go(agent, "Stop")
    assert out["decision"] == "block" and "divan land" in out["reason"]
    assert go(agent, "Stop") is None


@pytest.mark.parametrize("agent", AGENTS)
def test_stop_quiet_without_research_or_after_land(agent):
    assert go(agent, "Stop") is None
    go(agent, "PostToolUse", **web(agent))
    go(agent, "PostToolUse", **bash("cd kb && divan land a.md -m x", agent=agent))
    assert go(agent, "Stop") is None


def test_stop_honours_stop_hook_active_and_subagents():
    go("claude", "PostToolUse", **web("claude"))
    assert go("claude", "Stop", stop_hook_active=True) is None
    assert go("claude", "Stop", agent_id="sub1") is None
    assert go("claude", "Stop") is not None  # still armed for the root session


def test_stop_failed_land_still_blocks():
    go("claude", "PostToolUse", **web("claude"))
    go("claude", "PostToolUse", **bash("divan land a.md -m x", code=1))
    assert go("claude", "Stop") is not None


def test_codex_native_web_search_found_in_rollout(state):
    rollout = state / "rollout.jsonl"
    rollout.write_text('{"type":"response_item","payload":{"type":"web_search_call"}}\n')
    out = go("codex", "Stop", transcript_path=str(rollout))
    assert out["decision"] == "block"
    clean = state / "clean.jsonl"
    clean.write_text('{"type":"message"}\n')
    assert go("codex", "Stop", sid="other", transcript_path=str(clean)) is None


@pytest.mark.parametrize("agent", AGENTS)
def test_precompact_reminder(agent):
    assert go(agent, "PreCompact") is None
    go(agent, "PostToolUse", **web(agent))
    assert "divan new" in go(agent, "PreCompact")["systemMessage"]
    go(agent, "PostToolUse", **bash("divan land a.md -m x", agent=agent))
    assert go(agent, "PreCompact") is None


def test_sessions_are_isolated():
    go("claude", "PostToolUse", sid="a", **web("claude"))
    assert go("claude", "Stop", sid="b") is None
    assert go("claude", "Stop", sid="a") is not None


def test_garbage_input_is_silent():
    for raw in ["", "not json", "[]", "null", '{"session_id": 5}']:
        assert hooks.run("claude", "Stop", raw) is None
        assert hooks.run("codex", "PreToolUse", raw) is None
    assert hooks.run("claude", "Bogus", "{}") is None


def test_unsafe_session_id_stays_inside_state_dir(state):
    go("claude", "PostToolUse", sid="../../evil", **web("claude"))
    files = list((state / "state" / "divan" / "hooks").iterdir())
    assert len(files) == 1 and files[0].parent.name == "hooks"


def test_prune_removes_old_state(state):
    go("claude", "PostToolUse", sid="old", **web("claude"))
    f = next((state / "state" / "divan" / "hooks").iterdir())
    old = time.time() - 30 * 86400
    os.utime(f, (old, old))
    go("claude", "SessionStart", sid="new")
    assert not f.exists()


@pytest.mark.parametrize("agent", AGENTS)
def test_cli_contract(agent, state):
    env = {**os.environ, "XDG_STATE_HOME": str(state / "state"), "DIVAN_CONFIG": str(state / "cfg" / "config.toml"), "DIVAN_CACHE": str(state / "cache")}
    r = subprocess.run([sys.executable, "-m", "divan", "hook", agent, "PreToolUse"], env=env,
                       input=payload("PreToolUse", **web(agent)), capture_output=True, text=True)
    assert r.returncode == 0
    assert json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    r = subprocess.run([sys.executable, "-m", "divan", "hook", agent, "Stop"], env=env,
                       input="garbage", capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout == ""
