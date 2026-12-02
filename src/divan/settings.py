"""The `[agent]` table in the user config: what the hooks do, and how a person changes it.

Precedence: DIVAN_AGENT=off in the environment, then the config file, then the defaults.
Hooks read this on every call, so an edit takes effect without restarting anything.
"""
import os
import tomllib
from pathlib import Path

from .config import DEFAULT_CONFIG, ConfigError
from .tomledit import locked, q, set_key, write_checked

ONOFF = ("on", "off")
SPEC = {  # key: (default, allowed, what it does)
    "enabled": (True, "bool", "master switch for every divan hook"),
    "session_note": (True, "bool", "short search-first/save-after note when a session starts"),
    "search_first": ("deny-once", ("deny-once", "remind", "off"),
                     "first web search before `divan find`: deny it once, only remind, or do nothing"),
    "capture_reminder": (True, "bool", "remind to save after the first web research"),
    "compact_reminder": (True, "bool", "before compaction, remind to save unsaved research"),
    "stop_gate": ("block-once", ("block-once", "remind", "off"),
                  "unsaved research at stop: block once, only show a note, or do nothing"),
    "gate_headless": (False, "bool", "also block Stop in headless runs such as `claude -p`"),
    "note_extra": ("", "text", "text, or a file path whose text is appended to the session note"),
    "auto_pull": (True, "bool", "update corpus clones from their remotes in the background, at most hourly"),
}
TRUE = {"true", "on", "yes", "1"}
FALSE = {"false", "off", "no", "0"}
NOTE_EXTRA_MAX = 800


def config_path(env=os.environ) -> Path:
    return Path(os.path.expanduser(env.get("DIVAN_CONFIG", DEFAULT_CONFIG)))


def parse_value(key: str, raw: str):
    """Validate a command-line value for a key; returns the Python value."""
    if key not in SPEC:
        raise ConfigError(f"unknown setting '{key}' (settings: {', '.join(SPEC)})")
    _, allowed, _ = SPEC[key]
    if allowed == "bool":
        v = raw.strip().lower()
        if v in TRUE:
            return True
        if v in FALSE:
            return False
        raise ConfigError(f"{key} is on or off, got '{raw}'")
    if allowed == "text":
        return raw
    if raw not in allowed:
        raise ConfigError(f"{key} must be one of {', '.join(allowed)}, got '{raw}'")
    return raw


def _valid(key: str, v) -> bool:
    _, allowed, _ = SPEC[key]
    if allowed == "bool":
        return isinstance(v, bool)
    if allowed == "text":
        return isinstance(v, str)
    return v in allowed


def _read(cfg: Path) -> dict:
    try:
        return tomllib.loads(cfg.read_text(encoding="utf-8")).get("agent", {}) if cfg.is_file() else {}
    except (OSError, ValueError):
        return {}


def effective(env=os.environ) -> dict:
    """{key: (value, source)}; source is 'default', 'config', 'env DIVAN_AGENT' or 'config (invalid, ignored)'."""
    cfg = _read(config_path(env))
    out = {}
    for k, (default, _, _) in SPEC.items():
        if k in cfg:
            out[k] = (cfg[k], "config") if _valid(k, cfg[k]) else (default, "config (invalid, ignored)")
        else:
            out[k] = (default, "default")
    if env.get("DIVAN_AGENT", "").strip().lower() in FALSE:
        out["enabled"] = (False, "env DIVAN_AGENT")
    return out


def values(env=os.environ) -> dict:
    return {k: v for k, (v, _) in effective(env).items()}


def note_extra_text(value: str, env=os.environ) -> str:
    """note_extra is literal text, or the path of a file (relative to the config's folder)."""
    v = value.strip()
    if not v:
        return ""
    p = Path(os.path.expanduser(v))
    if not p.is_absolute():
        p = config_path(env).parent / p
    try:
        if p.is_file():
            v = p.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return v[:NOTE_EXTRA_MAX]


def set_value(key: str, raw: str, env=os.environ):
    value = parse_value(key, raw)
    cfg = config_path(env)
    with locked(cfg):
        _set_value_locked(cfg, key, value)
    return value, cfg


def _set_value_locked(cfg, key, value):
    text = cfg.read_text(encoding="utf-8") if cfg.is_file() else ""
    try:
        before = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{cfg}: {e}") from e
    if "agent" in before and not isinstance(before["agent"], dict):
        raise ConfigError(f"{cfg}: [agent] is not a table")
    literal = ("true" if value else "false") if isinstance(value, bool) else q(value)
    new = set_key(text, "agent", key, literal)
    exp = {**before, "agent": {**before.get("agent", {}), key: value}}
    write_checked(cfg, text, new, exp)
