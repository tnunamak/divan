"""`divan hook <agent> <event>`: the agent-side half of "search before research, save after".

The hook never breaks the agent: every failure path exits 0 with no output.
It makes no network calls itself and writes only small per-session state files under
the XDG state dir. SessionStart may start a detached `divan pull` (see pull.py) and never waits for it. Each behaviour can be changed or turned off in the `[agent]`
table of the user config (see settings.py), or all at once with DIVAN_AGENT=off.

Behaviour, by event:
  SessionStart  add the standing rule and the corpora this profile sees; start a background pull
                (at most hourly) and mention any corpus the last pull could not update.
  PreToolUse    on a web research tool, deny the first call if `divan find` has not run.
  PostToolUse   record `divan find`, `divan land`, and web research (reminder once).
  PreCompact    if research happened and nothing was landed, remind. (Not in Antigravity.)
  Stop          if research happened and nothing was landed, block once.
"""
import hashlib
import json
import os
import re
import signal
import stat
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import privdir, settings

AGENTS = ("claude", "codex", "antigravity")
PRUNE_AFTER = 14 * 86400
MAX_STDIN = 1 << 20            # a hook payload past this gets no decision
MAX_TRANSCRIPT_SCAN = 4 << 20  # bytes read from the end of a transcript
DEADLINE = 3.0                 # hard wall-clock limit for a whole hook run (DIVAN_HOOK_DEADLINE overrides, for tests)
SCAN_BUDGET = 1.0              # seconds; hook timeouts are several times this
WEB_TOOLS = {
    "claude": {"websearch", "webfetch"},
    "codex": {"webrun", "websearch", "webfetch", "web_search", "web_fetch"},  # webrun: Codex 2026-12
    "antigravity": {"search_web", "read_url_content"},
}
FIND_RE = re.compile(r"(?:^|[\s;&|(])divan\s+find\b")
LAND_RE = re.compile(r"(?:^|[\s;&|(])divan\s+land\b")

RULE = ("Before web research, run `divan find \"<topic>\"` to see what is already known. "
        "Save durable findings about the world (not your own project's work) with `divan new` and `divan land`.")


def change_line(key: str) -> str:
    return f"To change this: divan agent set {key} remind (or off)"


def off_line(key: str) -> str:
    return f"To turn this off: divan agent set {key} off"


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "divan" / "hooks"


MARKER_RE = re.compile(r"(?:claude|codex|antigravity)-[A-Za-z0-9_-]{1,80}(?:\.[a-z_]+\.once|\.json)")


class State:
    """Per-session flags, one marker file each (`<agent>-<sid>.<flag>.once`) in the state folder.
    Setting a flag only creates its own file, so concurrent hook processes cannot erase each
    other's flags. The folder is opened safely (see privdir); if it is unsafe or unwritable there
    is no durable state and nothing that needs it (deny, block) happens."""

    def __init__(self, agent: str, sid: str):
        self.prefix = f"{agent}-{sid}" if sid else None
        self.d = {}
        self._fd = None
        self._opened = False

    def _dir(self):
        if not self._opened:
            self._opened = True
            self._fd = privdir.open_dir(state_dir(), create=True, forbidden_mode=0o022)
        return self._fd

    def _name(self, k):
        return f"{self.prefix}.{k}.once"

    def get(self, k) -> bool:
        if self.d.get(k):
            return True
        fd = self._dir() if self.prefix else None
        return fd is not None and privdir.exists(fd, self._name(k))

    done = get

    def _create(self, k, excl: bool) -> bool:
        fd = self._dir() if self.prefix else None
        if fd is None:
            return False
        try:
            os.close(privdir.create_file(fd, self._name(k), excl))
            return True
        except OSError:
            return False

    def set(self, k):
        self.d[k] = True  # still true for this process if the folder is unusable
        self._create(k, excl=False)

    def claim(self, k) -> bool:
        """Win the one-time right to act on `k` for this session. Atomic across concurrent
        hook processes (O_CREAT|O_EXCL) and durable. False when we cannot be sure we won
        (no session id, unsafe or unwritable state dir, lost race): callers then stay silent and allow."""
        if not self._create(k, excl=True):
            return False
        self.d[k] = True
        return True


def state_dir_check(fix: bool) -> str | None:
    """Hooks refuse a state folder that others may write to, and then never deny or block.
    Early divan versions created it with the umask's mode (often 0775). Returns None when the
    folder is missing or usable, else one line for the user. With `fix`, a folder you own is
    made 0700 first (through an O_NOFOLLOW descriptor, so a swapped-in link is not followed)."""
    d = state_dir()
    if not privdir.POSIX:
        if not d.exists() and not d.is_symlink():
            return None
        if d.is_symlink() or not d.is_dir():
            return f"divan hooks cannot use {d}: it is not a readable folder, so they never deny or block."
        return None
    try:
        fd = os.open(d, privdir.DIR_FLAGS)
    except FileNotFoundError:
        return None
    except OSError:
        return f"divan hooks cannot use {d}: it is not a readable folder, so they never deny or block."
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid():
            return f"divan hooks cannot use {d}: another user owns it, so they never deny or block."
        if not st.st_mode & 0o022:
            return None
        if fix:
            os.fchmod(fd, 0o700)
            return f"Made {d} private (0700); divan hooks refuse a folder others can write to."
        return (f"divan hooks cannot use {d}: others can write to it, so they never deny or block. "
                "Fix: divan agent setup (or chmod 700 the folder).")
    except OSError as e:
        return f"divan hooks cannot use {d}: {e.strerror}."
    finally:
        privdir.close_dir(fd)


def prune(now: float | None = None) -> None:
    """Delete old regular files that carry divan's own marker names; nothing else."""
    now = now or time.time()
    fd = privdir.open_dir(state_dir(), create=False, forbidden_mode=0o022)
    if fd is None:
        return
    try:
        for name in privdir.listdir(fd):
            if not MARKER_RE.fullmatch(name):
                continue
            try:
                st = privdir.lstat(fd, name)
                if stat.S_ISREG(st.st_mode) and now - st.st_mtime > PRUNE_AFTER:
                    privdir.unlink(fd, name)
            except OSError:
                continue
    except OSError:
        pass
    finally:
        privdir.close_dir(fd)


# ---- per-agent field shims -------------------------------------------------

@dataclass
class Event:
    agent: str
    sid: str
    tool: str          # tool name as the agent reports it
    command: str       # shell command, if the tool is a shell tool
    ok: bool           # the tool call succeeded (PostToolUse)
    transcript: str
    continuing: bool   # a stop hook already kept the agent going (loop guard)
    subagent: bool
    headless: bool = False

    @property
    def web(self) -> bool:
        return self.tool.lower() in WEB_TOOLS[self.agent]


def _sid(raw) -> str:
    raw = str(raw or "")
    if not raw:
        return ""
    if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", raw):
        return raw
    return hashlib.sha1(raw.encode()).hexdigest()[:20]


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


def _claude_like(agent: str, d: dict) -> Event:
    """Claude Code and Codex: snake_case fields, tool_name/tool_input/tool_response."""
    ti = d.get("tool_input") or d.get("toolInput") or {}
    if isinstance(ti, str):
        cmd = ti
    else:
        c = ti.get("command") or ti.get("cmd") or ""
        cmd = " ".join(map(str, c)) if isinstance(c, list) else str(c)
    resp = d.get("tool_response", d.get("toolResponse"))
    ok = True
    if isinstance(resp, dict) and (resp.get("is_error") or resp.get("isError") or resp.get("interrupted")):
        ok = False
    elif _exit_code(resp) not in (None, 0):
        ok = False
    return Event(agent, _sid(d.get("session_id") or d.get("sessionId") or d.get("conversation_id")),
                 str(d.get("tool_name") or d.get("toolName") or ""), cmd, ok,
                 str(d.get("transcript_path") or ""), bool(d.get("stop_hook_active")),
                 bool(d.get("agent_id")))


def _antigravity(d: dict) -> Event:
    """Antigravity: camelCase protojson; toolCall {name, args}; `error` set when the tool failed."""
    tc = d.get("toolCall") or {}
    args = tc.get("args") or {}
    cmd = args.get("CommandLine") or args.get("command") or ""
    return Event("antigravity", _sid(d.get("conversationId")), str(tc.get("name") or ""), str(cmd),
                 not d.get("error"), str(d.get("transcriptPath") or ""),
                 bool(d.get("continuationActive")), bool(d.get("parentConversationId")))


def is_headless(agent: str, env) -> bool:
    """A run whose last message is a result for a parent process, not a person.
    Claude: CLAUDE_CODE_ENTRYPOINT is sdk-cli (-p), sdk-ts or sdk-py; `cli`, `t3-code`
    and anything unknown or absent are interactive.
    TODO(codex, antigravity): no documented or observed headless signal in their hook
    payloads or environment; capture a real `codex exec` / `agy` run with DIVAN_HOOK_LOG
    to settle it. Until then they count as not headless."""
    if agent == "claude":
        return str(env.get("CLAUDE_CODE_ENTRYPOINT", "")).startswith("sdk")
    return False


def parse(agent: str, d: dict) -> Event:
    return _antigravity(d) if agent == "antigravity" else _claude_like(agent, d)


def native_web_search(ev: Event) -> bool:
    """Codex's hosted web search skips hooks; it shows only in the rollout file.
    Scan from the end, bounded in bytes and time; any doubt means "no"."""
    if not ev.transcript:
        return False
    needle = b'"web_search_call"'
    chunk = 1 << 18
    deadline = time.monotonic() + SCAN_BUDGET
    try:
        with open(ev.transcript, "rb") as f:
            pos = f.seek(0, os.SEEK_END)
            floor = max(0, pos - MAX_TRANSCRIPT_SCAN)
            tail = b""
            while pos > floor:
                if time.monotonic() > deadline:
                    return False
                start = max(floor, pos - chunk)
                f.seek(start)
                buf = f.read(pos - start) + tail
                if needle in buf:
                    return True
                tail = buf[:len(needle) - 1]
                pos = start
    except (OSError, ValueError):
        return False
    return False


# ---- output, per agent -----------------------------------------------------

def out_context(agent: str, event: str, text: str):
    """Text the agent's model sees. Antigravity only accepts injected steps at session start."""
    if agent == "antigravity":
        if event == "SessionStart":
            return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}
        return None
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def out_deny(agent: str, reason: str):
    if agent == "antigravity":
        return {"decision": "deny", "reason": reason}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def out_remind_tool(agent: str, text: str):
    if agent == "antigravity":
        return {"decision": "allow", "reason": text}
    return out_context(agent, "PreToolUse", text)


def out_block_stop(agent: str, reason: str):
    return {"decision": "continue" if agent == "antigravity" else "block", "reason": reason}


def out_note_to_user(agent: str, text: str):
    return None if agent == "antigravity" else {"systemMessage": text}


# ---- handlers --------------------------------------------------------------

def _context():
    try:
        from .config import load_context
        return load_context(None, None)
    except Exception:
        return None


def _corpora_line(ctx) -> str:
    if ctx is None or not ctx.corpora:
        return ""
    names = ", ".join(c.name + (" (write)" if c.name == ctx.write else "") for c in ctx.corpora.values())
    return (f"Corpora in profile '{ctx.profile}': {names}. "
            "Run `divan guide <corpus>` before writing to one.")


def _pull_lines(ctx, cfg) -> list[str]:
    """Start a background pull if one is due; report corpora the previous pull could not update."""
    if ctx is None:
        return []
    from . import pull
    try:
        pull.maybe_start(ctx, cfg["auto_pull"])
        lines = pull.problems(ctx) if cfg["auto_pull"] else []
    except Exception:
        return []
    if lines:
        lines.append("Search results may be out of date; `divan pull` retries and prints the reason.")
    return lines


def session_start(ev, st, cfg):
    prune()
    ctx = _context()
    pulls = _pull_lines(ctx, cfg)
    if not cfg["session_note"]:
        return None
    lines = ["divan knowledge base is installed.", RULE]
    c = _corpora_line(ctx)
    if c:
        lines.append(c)
    lines += pulls
    extra = settings.note_extra_text(cfg["note_extra"])
    if extra:
        lines.append(extra)
    return out_context(ev.agent, "SessionStart", "\n".join(lines))


def pre_tool_use(ev, st, cfg):
    mode = cfg["search_first"]
    if mode == "off" or ev.subagent or not ev.web or st.get("found") or st.done("denied"):
        return None
    if not st.claim("denied"):
        return None
    if mode == "remind":
        return out_remind_tool(ev.agent, "Reminder: run `divan find \"<topic>\"` before web research, "
                               "so you do not redo what the knowledge base already holds. "
                               + off_line("search_first"))
    return out_deny(ev.agent, (
        "Run `divan find \"<topic>\"` first to see what the knowledge base already holds, "
        "then retry this call. This check happens once per session. " + change_line("search_first")))


def post_tool_use(ev, st, cfg):
    if ev.web:
        st.set("researched")
        if cfg["capture_reminder"] and not st.done("reminded") and st.claim("reminded"):
            return out_context(ev.agent, "PostToolUse",
                               "You did web research. Before finishing, save durable findings with "
                               "`divan new` + `divan land` (run `divan guide <corpus>` first). "
                               + off_line("capture_reminder"))
        return None
    if ev.command and ev.ok:
        if FIND_RE.search(ev.command):
            st.set("found")
        if LAND_RE.search(ev.command):
            st.set("landed")
    return None


def pre_compact(ev, st, cfg):
    if cfg["compact_reminder"] and st.get("researched") and not st.get("landed"):
        return out_note_to_user(ev.agent, "divan: research happened this session and nothing was landed. "
                                "Capture durable findings with `divan new` + `divan land` before context is lost. "
                                + off_line("compact_reminder"))
    return None


def stop(ev, st, cfg):
    mode = cfg["stop_gate"]
    if mode == "off" or ev.continuing or ev.subagent or st.done("blocked"):
        return None
    if ev.headless and not cfg["gate_headless"]:
        return None
    if ev.agent == "codex" and not st.get("researched") and native_web_search(ev):
        st.set("researched")
    if not (st.get("researched") and not st.get("landed")):
        return None
    if not st.claim("blocked"):
        return None
    if mode == "remind":
        return out_note_to_user(ev.agent, "divan: you did research this session and nothing was landed. "
                                "Save durable findings with `divan new` + `divan land`. " + off_line("stop_gate"))
    return out_block_stop(ev.agent, (
        "You did research this session and landed nothing. Capture the durable findings with "
        "`divan new` + `divan land`, or say in one sentence why nothing here is durable, then finish. "
        + change_line("stop_gate")))


HANDLERS = {"SessionStart": session_start, "PreToolUse": pre_tool_use, "PostToolUse": post_tool_use,
            "PreCompact": pre_compact, "Stop": stop}


def run(agent: str, event: str, raw: str, env=os.environ) -> dict | None:
    """Pure-ish entry point: returns the JSON object to print, or None."""
    h = HANDLERS.get(event)
    if h is None or agent not in AGENTS:
        return None
    try:
        cfg = settings.values(env)
        if not cfg["enabled"]:
            return None
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            return None
        ev = parse(agent, data)
        ev.headless = is_headless(agent, env)
        return h(ev, State(agent, ev.sid), cfg)
    except Exception:
        return None


def _expire(*_):
    os._exit(0)  # out of time: no output, no decision, exit 0


_WATCHDOG: threading.Timer | None = None


def _arm_deadline() -> None:
    global _WATCHDOG
    try:
        limit = float(os.environ.get("DIVAN_HOOK_DEADLINE") or DEADLINE)
        if hasattr(signal, "SIGALRM") and hasattr(signal, "setitimer"):
            signal.signal(signal.SIGALRM, _expire)
            signal.setitimer(signal.ITIMER_REAL, limit)
        elif limit > 0:
            _WATCHDOG = threading.Timer(limit, lambda: _expire(0, None))
            _WATCHDOG.daemon = True
            _WATCHDOG.start()
    except (ValueError, OSError, AttributeError):
        pass


def main(agent: str, event: str) -> int:
    _arm_deadline()  # covers a stdin that never closes and any slow file read
    try:
        data = sys.stdin.buffer.read(MAX_STDIN + 1)
    except Exception:
        data = b""
    too_big = len(data) > MAX_STDIN
    raw = data.decode("utf-8", "replace")
    out = None if too_big else run(agent, event, raw)
    if out is None and agent == "antigravity":
        # Antigravity's contract wants a JSON object on every call; PreToolUse needs a decision.
        out = {"decision": "allow"} if event == "PreToolUse" else {}
    text = json.dumps(out) if out is not None else ""
    # The deadline stays armed through every write and the final flush; if it fires, _expire exits 0 at once.
    _log(agent, event, raw, text)
    try:
        if text:
            sys.stdout.write(text)
        sys.stdout.flush()
    except (OSError, ValueError):   # BrokenPipeError is an OSError: the reader went away
        _disarm()
        _quiet_exit()
    _disarm()
    return 0


def _quiet_exit():
    """Exit 0 without Python's own flush-at-exit trying (and failing) to write again."""
    try:
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    except OSError:
        pass
    os._exit(0)


def _disarm() -> None:
    global _WATCHDOG
    if _WATCHDOG is not None:
        _WATCHDOG.cancel()
        _WATCHDOG = None
    try:
        signal.setitimer(signal.ITIMER_REAL, 0)
    except (ValueError, OSError, AttributeError):
        pass


def _log(agent: str, event: str, raw: str, out: str) -> None:
    """DIVAN_HOOK_LOG=<dir>: keep each call's raw stdin and output, for capturing real payloads.
    These files hold raw prompts and tool input: the folder must be private to you (0700, created
    so if we make it), each file is 0600, and everything is written relative to the opened folder."""
    d = os.environ.get("DIVAN_HOOK_LOG")
    if not d:
        return
    fd = privdir.open_dir(Path(d), create=True, forbidden_mode=0o077)
    if fd is None:
        return
    try:
        stem = f"{time.time_ns()}-{os.getpid()}-{agent}-{event}"
        for ext, text in (("stdin", raw), ("stdout", out)):
            f = os.fdopen(privdir.create_file(fd, f"{stem}.{ext}", excl=True), "w")
            with f:
                f.write(text)
    except OSError:
        pass
    finally:
        privdir.close_dir(fd)
