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
        f'[corpora.notes]\npath = {json.dumps(str(kb))}\n[profiles.default]\ncorpora = ["notes"]\nwrite = "notes"\n')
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


# Recorded from a live `codex exec` run (2026-12-02); ids and paths shortened.
CODEX_WEBRUN = {"turn_id": "t1", "model": "m", "permission_mode": "bypassPermissions",
                "tool_name": "webrun", "tool_use_id": "exec-1",
                "tool_input": {"search_query": [{"q": "astral uv latest release"}], "response_length": "short"}}
CODEX_FIND = {"tool_name": "Bash", "tool_use_id": "exec-0",
              "tool_input": {"command": "cat SKILL.md && divan find 'uv latest version'"},
              "tool_response": "Warning: truncated output\n..."}


def test_codex_webrun_counts_as_web_research():
    out = go("codex", "PreToolUse", **CODEX_WEBRUN)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    first = go("codex", "PostToolUse", tool_response=[{"type": "input_text", "text": "r"}], **CODEX_WEBRUN)
    assert "divan new" in first["hookSpecificOutput"]["additionalContext"]
    out = go("codex", "Stop", stop_hook_active=False, last_assistant_message="done")
    assert out["decision"] == "block"


def test_codex_plain_text_find_output_counts_as_success():
    assert go("codex", "PostToolUse", **CODEX_FIND) is None
    assert go("codex", "PreToolUse", **CODEX_WEBRUN) is None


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
    assert files and all(f.parent.name == "hooks" for f in files)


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


# ---- review fixes: once means once, bounded reads, subagents, hook log ------

def _denied(out):
    return bool(out) and (out.get("hookSpecificOutput", {}).get("permissionDecision") == "deny")


def test_deny_once_stays_silent_when_state_dir_is_read_only(state):
    d = state / "state" / "divan" / "hooks"
    d.mkdir(parents=True)
    d.chmod(0o500)
    try:
        if os.access(d, os.W_OK):
            pytest.skip("cannot make a directory read-only here (running as root?)")
        for _ in range(3):
            assert go("claude", "PreToolUse", **web("claude")) is None
    finally:
        d.chmod(0o700)


@pytest.mark.parametrize("agent", AGENTS)
def test_no_session_id_means_no_deny_and_no_block(agent):
    assert hooks.run(agent, "PreToolUse", json.dumps(dict(web(agent), hook_event_name="PreToolUse"))) is None
    # a Stop that would block (research happened) also stays silent without an id
    assert hooks.run(agent, "Stop", json.dumps({"hook_event_name": "Stop"})) is None


def test_concurrent_pretooluse_exactly_one_denies(state):
    code = ("import sys,json;from divan import hooks;"
            "o=hooks.run('claude','PreToolUse',sys.stdin.read());print(json.dumps(o))")
    env = dict(os.environ, XDG_STATE_HOME=str(state / "state"), DIVAN_CONFIG=str(state / "cfg" / "c.toml"))
    pl = payload("PreToolUse", sid="race", **web("claude"))
    ps = [subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           text=True, env=env) for _ in range(8)]
    outs = [p.communicate(pl)[0].strip() for p in ps]
    assert sum(o != "null" for o in outs) == 1


def test_concurrent_stop_exactly_one_blocks(state):
    go("claude", "PostToolUse", sid="r2", **web("claude"))
    code = ("import sys,json;from divan import hooks;"
            "o=hooks.run('claude','Stop',sys.stdin.read());print(json.dumps(o))")
    env = dict(os.environ, XDG_STATE_HOME=str(state / "state"), DIVAN_CONFIG=str(state / "cfg" / "c.toml"))
    pl = payload("Stop", sid="r2")
    ps = [subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           text=True, env=env) for _ in range(8)]
    outs = [p.communicate(pl)[0].strip() for p in ps]
    assert sum(o != "null" for o in outs) == 1


def test_subagent_web_call_is_not_denied():
    assert go("claude", "PreToolUse", agent_id="a1", **web("claude")) is None
    assert _denied(go("claude", "PreToolUse", **web("claude")))


def test_antigravity_subagent_is_not_denied():
    p = json.dumps({"conversationId": "c1", "parentConversationId": "p", "toolCall": {"name": "search_web", "args": {}}})
    assert hooks.run("antigravity", "PreToolUse", p) is None


def test_large_codex_transcript_is_scanned_from_the_end(state):
    t = state / "rollout.jsonl"
    with open(t, "wb") as f:
        f.write(b'{"type":"web_search_call"}\n')           # at the start: beyond the byte cap
        f.write(b"x" * (hooks.MAX_TRANSCRIPT_SCAN + 1000) + b"\n")
    ev = hooks.Event("codex", "s", "", "", True, str(t), False, False)
    assert hooks.native_web_search(ev) is False            # bounded: gives up, no decision
    with open(t, "ab") as f:
        f.write(b'{"type":"web_search_call"}\n')
    assert hooks.native_web_search(ev) is True              # found near the end


def test_transcript_match_across_chunk_boundary(state, monkeypatch):
    t = state / "r.jsonl"
    body = b"y" * 50 + b'"web_search_call"' + b"z" * ((1 << 18) - 12)  # first chunk starts inside the needle
    t.write_bytes(body)
    assert hooks.native_web_search(hooks.Event("codex", "s", "", "", True, str(t), False, False))


def test_transcript_scan_respects_time_budget(state, monkeypatch):
    t = state / "r.jsonl"
    t.write_bytes(b"x" * (3 << 20))
    monkeypatch.setattr(hooks, "SCAN_BUDGET", -1.0)
    assert hooks.native_web_search(hooks.Event("codex", "s", "", "", True, str(t), False, False)) is False


def test_oversized_stdin_gets_no_decision(state):
    big = json.dumps(dict(session_id="big", tool_name="WebSearch", pad="x" * (hooks.MAX_STDIN + 10)))
    env = dict(os.environ, XDG_STATE_HOME=str(state / "state"), DIVAN_CONFIG=str(state / "cfg" / "c.toml"))
    r = subprocess.run([sys.executable, "-m", "divan", "hook", "claude", "PreToolUse"], input=big,
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0 and r.stdout == ""


def test_hook_log_records_raw_stdin_and_output(state):
    logdir = state / "hooklog"
    env = dict(os.environ, XDG_STATE_HOME=str(state / "state"), DIVAN_CONFIG=str(state / "cfg" / "c.toml"),
               DIVAN_HOOK_LOG=str(logdir))
    pl = payload("PreToolUse", sid="lg", **web("claude"))
    r = subprocess.run([sys.executable, "-m", "divan", "hook", "claude", "PreToolUse"], input=pl,
                       capture_output=True, text=True, env=env)
    ins = list(logdir.glob("*.stdin"))
    outs = list(logdir.glob("*.stdout"))
    assert len(ins) == 1 and ins[0].read_text() == pl
    assert outs[0].read_text() == r.stdout and "deny" in r.stdout


def _hook_env(state, **extra):
    return dict(os.environ, XDG_STATE_HOME=str(state / "state"), DIVAN_CONFIG=str(state / "cfg" / "c.toml"),
                DIVAN_HOOK_DEADLINE="0.7", **extra)


def test_stdin_that_never_closes_is_cut_off_at_the_deadline(state):
    p = subprocess.Popen([sys.executable, "-m", "divan", "hook", "claude", "PreToolUse"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True, env=_hook_env(state))
    try:
        p.stdin.write('{"session_id": "x"')   # partial JSON, and the pipe stays open
        p.stdin.flush()
        t0 = time.monotonic()
        out = p.stdout.read()
        p.wait(timeout=5)
        assert time.monotonic() - t0 < 4
        assert p.returncode == 0 and out == ""
    finally:
        p.kill()


@pytest.mark.skipif(os.name == "nt", reason="os.mkfifo is POSIX-only")
def test_slow_transcript_read_is_cut_off_at_the_deadline(state):
    fifo = state / "rollout.fifo"
    os.mkfifo(fifo)   # open() blocks until a writer appears; none ever does
    go("codex", "PostToolUse", sid="ft", tool_name="Bash", tool_input={"command": "ls"})
    pl = payload("Stop", sid="ft", transcript_path=str(fifo))
    t0 = time.monotonic()
    r = subprocess.run([sys.executable, "-m", "divan", "hook", "codex", "Stop"], input=pl, capture_output=True,
                       text=True, env=_hook_env(state), timeout=10)
    assert time.monotonic() - t0 < 5
    assert r.returncode == 0 and r.stdout == ""


def test_interleaved_callbacks_do_not_lose_each_others_flags(state):
    # two processes load state, then each sets a different flag: both must survive
    a = hooks.State("claude", "il")
    b = hooks.State("claude", "il")
    a.get("found"), b.get("found")      # both have "read" the (empty) state
    a.set("found")
    b.set("researched")
    c = hooks.State("claude", "il")
    assert c.get("found") and c.get("researched") and not c.get("landed")
    b.set("landed")
    assert hooks.State("claude", "il").get("found")


def test_concurrent_processes_setting_different_flags_all_survive(state):
    code = "import sys;from divan import hooks;hooks.State('claude','cc').set(sys.argv[1])"
    env = _hook_env(state)
    ps = [subprocess.Popen([sys.executable, "-c", code, k], env=env) for k in ("found", "researched", "landed")]
    assert all(p.wait() == 0 for p in ps)
    s = hooks.State("claude", "cc")
    assert s.get("found") and s.get("researched") and s.get("landed")


def test_output_that_blocks_on_a_full_pipe_is_cut_off_at_the_deadline(state):
    code = ("from divan import hooks;"
            "hooks.run=lambda *a, **k: {'x': 'a' * 400000};"
            "hooks.main('claude', 'Stop')")
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                         env=_hook_env(state))      # nobody reads stdout: the pipe fills and the write blocks
    try:
        t0 = time.monotonic()
        p.wait(timeout=6)
        assert time.monotonic() - t0 < 4 and p.returncode == 0
    finally:
        p.kill()
        p.stdout.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_hook_log_is_private(state):
    logdir = state / "hl"
    env = _hook_env(state, DIVAN_HOOK_LOG=str(logdir))
    subprocess.run([sys.executable, "-m", "divan", "hook", "claude", "PreToolUse"],
                   input=payload("PreToolUse", sid="pv", **web("claude")), text=True, env=env, capture_output=True)
    assert (logdir.stat().st_mode & 0o777) == 0o700
    files = list(logdir.iterdir())
    assert files and all((f.stat().st_mode & 0o777) == 0o600 for f in files)
    assert {f.suffix for f in files} == {".stdin", ".stdout"}      # nothing else is written there


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_hook_log_refuses_a_group_or_world_writable_folder(state):
    logdir = state / "open"
    logdir.mkdir()
    logdir.chmod(0o777)
    subprocess.run([sys.executable, "-m", "divan", "hook", "claude", "PreToolUse"],
                   input=payload("PreToolUse", sid="pw", **web("claude")), text=True,
                   env=_hook_env(state, DIVAN_HOOK_LOG=str(logdir)), capture_output=True)
    assert list(logdir.iterdir()) == []


def _run_cli(state, agent, event, pl, **extra):
    return subprocess.run([sys.executable, "-m", "divan", "hook", agent, event], input=pl, text=True,
                          capture_output=True, env=_hook_env(state, **extra))


def test_symlinked_state_dir_is_never_followed_or_pruned_through(state):
    victim = state / "victim"
    victim.mkdir()
    old = time.time() - 30 * 86400
    bait = [victim / "claude-x.found.once", victim / "claude-x.json", victim / "notes.txt"]
    for f in bait:
        f.write_text("keep me")
        os.utime(f, (old, old))
    hooks_dir = state / "state" / "divan" / "hooks"
    hooks_dir.parent.mkdir(parents=True)
    hooks_dir.symlink_to(victim)
    r = _run_cli(state, "claude", "SessionStart", payload("SessionStart", sid="sym"))
    assert r.returncode == 0
    r = _run_cli(state, "claude", "PreToolUse", payload("PreToolUse", sid="sym", **web("claude")))
    assert r.returncode == 0 and r.stdout == ""          # no durable state: allow, silently
    r = _run_cli(state, "claude", "PostToolUse", payload("PostToolUse", sid="sym", **web("claude")))
    assert r.returncode == 0
    assert all(f.read_text() == "keep me" for f in bait)
    assert sorted(p.name for p in victim.iterdir()) == sorted(f.name for f in bait)   # nothing created either


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_group_writable_state_dir_is_refused(state):
    d = state / "state" / "divan" / "hooks"
    d.mkdir(parents=True)
    d.chmod(0o775)
    assert go("claude", "PreToolUse", sid="gw", **web("claude")) is None
    assert list(d.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_open_state_dir_is_reported_then_fixed(state):
    d = state / "state" / "divan" / "hooks"
    d.mkdir(parents=True)
    d.chmod(0o775)
    assert "others can write" in hooks.state_dir_check(fix=False)
    assert (d.stat().st_mode & 0o777) == 0o775
    r = subprocess.run([sys.executable, "-m", "divan", "agent", "config"], capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
    assert "WARNING: divan hooks cannot use" in r.stdout and (d.stat().st_mode & 0o777) == 0o775
    assert "private" in hooks.state_dir_check(fix=True)
    assert (d.stat().st_mode & 0o777) == 0o700
    assert hooks.state_dir_check(fix=True) is None
    assert go("claude", "PreToolUse", sid="fx", **web("claude")) is not None


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_state_dir_check_does_not_follow_a_link(state):
    real = state / "elsewhere"
    real.mkdir()
    real.chmod(0o775)
    (state / "state" / "divan").mkdir(parents=True)
    (state / "state" / "divan" / "hooks").symlink_to(real)
    assert "not a readable folder" in hooks.state_dir_check(fix=True)
    assert (real.stat().st_mode & 0o777) == 0o775


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_state_dir_created_by_divan_is_private(state):
    go("claude", "PostToolUse", sid="pr", **web("claude"))
    assert ((state / "state" / "divan" / "hooks").stat().st_mode & 0o777) == 0o700


@pytest.mark.skipif(os.name == "nt", reason="os.utime follow_symlinks=False is POSIX-only")
def test_prune_removes_only_old_regular_marker_files(state):
    go("claude", "PostToolUse", sid="p1", **web("claude"))
    d = state / "state" / "divan" / "hooks"
    old = time.time() - 30 * 86400
    marker = next(d.iterdir())
    other = d / "unrelated.txt"
    other.write_text("x")
    target = state / "outside.txt"
    target.write_text("x")
    link = d / "claude-lnk.found.once"
    link.symlink_to(target)
    for f in (marker, other):
        os.utime(f, (old, old))
    os.utime(link, (old, old), follow_symlinks=False)
    os.utime(target, (old, old))
    go("claude", "SessionStart", sid="p2")
    assert not marker.exists()
    assert other.exists() and target.exists() and link.is_symlink()


def test_closed_pipe_on_stdout_exits_zero_quietly(state):
    r, w = os.pipe()
    os.close(r)                                         # the reader is gone before the hook writes
    p = subprocess.run([sys.executable, "-m", "divan", "hook", "claude", "PreToolUse"],
                       input=payload("PreToolUse", sid="bp", **web("claude")), text=True,
                       stdout=w, stderr=subprocess.PIPE, env=_hook_env(state))
    os.close(w)
    assert p.returncode == 0 and p.stderr == ""


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
@pytest.mark.parametrize("mode", [0o750, 0o770, 0o707])
def test_existing_log_dir_with_group_or_other_bits_is_not_used(state, mode):
    d = state / f"log{mode:o}"
    d.mkdir()
    d.chmod(mode)
    _run_cli(state, "claude", "PreToolUse", payload("PreToolUse", sid="lg", **web("claude")), DIVAN_HOOK_LOG=str(d))
    assert list(d.iterdir()) == []


def test_symlinked_log_dir_is_not_used(state):
    real = state / "realdir"
    real.mkdir(mode=0o700)
    link = state / "loglink"
    link.symlink_to(real)
    _run_cli(state, "claude", "PreToolUse", payload("PreToolUse", sid="lk", **web("claude")), DIVAN_HOOK_LOG=str(link))
    assert list(real.iterdir()) == []


def test_private_existing_log_dir_is_used(state):
    d = state / "mine"
    d.mkdir(mode=0o700)
    _run_cli(state, "claude", "PreToolUse", payload("PreToolUse", sid="ok", **web("claude")), DIVAN_HOOK_LOG=str(d))
    assert len(list(d.iterdir())) == 2
