"""`divan hook <agent> <event>`: the agent-side half of "search before research, save after".

The hook never breaks the agent: every failure path exits 0 with no output.
It makes no network calls and writes only small per-session state files under
the XDG state dir.

Behaviour, by event:
  SessionStart  add the standing rule and the corpora this profile sees.
  PreToolUse    on a web research tool, deny the first call if `divan find` has not run.
  PostToolUse   record `divan find`, `divan land`, and web research (reminder once).
  PreCompact    if research happened and nothing was landed, remind.
  Stop          if research happened and nothing was landed, block once.
"""
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

PRUNE_AFTER = 14 * 86400
WEB_TOOLS = {"websearch", "webfetch", "web_search", "web_fetch"}
FIND_RE = re.compile(r"(?:^|[\s;&|(])divan\s+find\b")
LAND_RE = re.compile(r"(?:^|[\s;&|(])divan\s+land\b")

RULE = ("Before web research, run `divan find \"<topic>\"` to see what is already known. "
        "Save durable findings about the world (not your own project's work) with `divan new` and `divan land`.")


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "divan" / "hooks"


def _sid(data: dict) -> str:
    raw = str(data.get("session_id") or data.get("sessionId") or data.get("conversation_id") or "")
    if not raw:
        return ""
    if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", raw):
        return raw
    return hashlib.sha1(raw.encode()).hexdigest()[:20]


class State:
    KEYS = ("found", "researched", "landed", "reminded", "denied", "blocked")

    def __init__(self, agent: str, sid: str):
        self.path = state_dir() / f"{agent}-{sid}.json" if sid else None
        self.d = {}
        if self.path and self.path.exists():
            try:
                self.d = json.loads(self.path.read_text())
            except (OSError, ValueError):
                self.d = {}

    def get(self, k):
        return bool(self.d.get(k))

    def set(self, k):
        self.d[k] = True
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self.d))
            os.replace(tmp, self.path)
        except OSError:
            pass


def prune(now: float | None = None) -> None:
    now = now or time.time()
    try:
        for f in state_dir().iterdir():
            if now - f.stat().st_mtime > PRUNE_AFTER:
                f.unlink(missing_ok=True)
    except OSError:
        pass


# ---- per-agent field shims -------------------------------------------------

def tool_name(data: dict) -> str:
    return str(data.get("tool_name") or data.get("toolName") or "")


def is_web_tool(name: str) -> bool:
    return name.lower() in WEB_TOOLS


def command_of(data: dict) -> str:
    ti = data.get("tool_input") or data.get("toolInput") or {}
    if isinstance(ti, str):
        return ti
    c = ti.get("command") or ti.get("cmd") or ""
    return " ".join(map(str, c)) if isinstance(c, list) else str(c)


def _exit_code(v):
    if isinstance(v, dict):
        for k in ("exit_code", "exitCode", "returncode"):
            if isinstance(v.get(k), int):
                return v[k]
        for x in v.values():
            r = _exit_code(x)
            if r is not None:
                return r
    elif isinstance(v, str) and v.lstrip().startswith("{"):
        try:
            return _exit_code(json.loads(v))
        except ValueError:
            return None
    return None


def succeeded(data: dict) -> bool:
    resp = data.get("tool_response", data.get("toolResponse"))
    if isinstance(resp, dict) and (resp.get("is_error") or resp.get("isError") or resp.get("interrupted")):
        return False
    code = _exit_code(resp)
    return code in (None, 0)


def native_web_search(data: dict) -> bool:
    """Codex's hosted web search skips hooks; it shows only in the rollout file."""
    p = data.get("transcript_path")
    if not p:
        return False
    try:
        with open(p, "rb") as f:
            return b'"web_search_call"' in f.read()
    except OSError:
        return False


# ---- output ----------------------------------------------------------------

def _context(event: str, text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def _corpora_line() -> str:
    try:
        from .config import load_context
        ctx = load_context(None, None)
    except Exception:
        return ""
    if not ctx.corpora:
        return ""
    names = ", ".join(c.name + (" (write)" if c.name == ctx.write else "") for c in ctx.corpora.values())
    return (f"Corpora in profile '{ctx.profile}': {names}. "
            "Run `divan guide <corpus>` before writing to one.")


def session_start(data, st, agent):
    prune()
    lines = ["divan knowledge base is installed.", RULE]
    c = _corpora_line()
    if c:
        lines.append(c)
    return _context("SessionStart", "\n".join(lines))


def pre_tool_use(data, st, agent):
    if not is_web_tool(tool_name(data)) or st.get("found") or st.get("denied"):
        return None
    st.set("denied")
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": (
            "Run `divan find \"<topic>\"` first to see what the knowledge base already holds, "
            "then retry this call. This check happens once per session.")}}


def post_tool_use(data, st, agent):
    name = tool_name(data)
    if is_web_tool(name):
        st.set("researched")
        if not st.get("reminded"):
            st.set("reminded")
            return _context("PostToolUse",
                            "You did web research. Before finishing, save durable findings with "
                            "`divan new` + `divan land` (run `divan guide <corpus>` first).")
        return None
    cmd = command_of(data)
    if cmd and succeeded(data):
        if FIND_RE.search(cmd):
            st.set("found")
        if LAND_RE.search(cmd):
            st.set("landed")
    return None


def pre_compact(data, st, agent):
    if st.get("researched") and not st.get("landed"):
        return {"systemMessage": "divan: research happened this session and nothing was landed. "
                "Capture durable findings with `divan new` + `divan land` before context is lost."}
    return None


def stop(data, st, agent):
    if data.get("stop_hook_active") or data.get("agent_id") or st.get("blocked"):
        return None
    if agent == "codex" and not st.get("researched") and native_web_search(data):
        st.set("researched")
    if st.get("researched") and not st.get("landed"):
        st.set("blocked")
        return {"decision": "block", "reason": (
            "You did research this session and landed nothing. Capture the durable findings with "
            "`divan new` + `divan land`, or say in one sentence why nothing here is durable, then finish.")}
    return None


HANDLERS = {"SessionStart": session_start, "PreToolUse": pre_tool_use, "PostToolUse": post_tool_use,
            "PreCompact": pre_compact, "Stop": stop}


def run(agent: str, event: str, raw: str) -> dict | None:
    """Pure-ish entry point: returns the JSON object to print, or None."""
    h = HANDLERS.get(event)
    if h is None:
        return None
    try:
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            return None
        return h(data, State(agent, _sid(data)), agent)
    except Exception:
        return None


def main(agent: str, event: str) -> int:
    try:
        raw = sys.stdin.read()
    except Exception:
        raw = ""
    out = run(agent, event, raw)
    if out:
        sys.stdout.write(json.dumps(out))
    return 0
