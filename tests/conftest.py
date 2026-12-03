import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CANARY = "zxqcanary-private-title"


def write(p: Path, text: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")


def minimal_env(home: Path, **extra: str) -> dict[str, str]:
    """A stripped subprocess environment that still runs Python and git on Windows."""
    if os.name == "nt":
        env = {k: v for k, v in os.environ.items()
               if k.upper() in {"SYSTEMROOT", "COMSPEC", "WINDIR", "PATHEXT", "TEMP", "TMP", "PATH"}}
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
    else:
        env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
    env.update(extra)
    return env


@pytest.fixture(autouse=True)
def private_state(tmp_path, monkeypatch):
    """No test reads or writes the real XDG state dir (hook markers, pull records) or the real config."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.setenv("DIVAN_CONFIG", str(tmp_path / "no-real-config" / "config.toml"))


@pytest.fixture
def world(tmp_path):
    priv, team = tmp_path / "private", tmp_path / "team"
    write(priv / "notes" / "secret-plan.md",
          f"---\ntitle: {CANARY} budget\ntags: [budget]\n---\nThe {CANARY} snippet about retry budgets.\n")
    write(priv / "notes" / "shared-topic.md", "---\ntitle: Retry backoff\n---\nBackoff with jitter for retry.\n")
    write(team / "notes" / "retry.md", "---\ntitle: Team retry guide\nstatus: draft\n---\nRetry with exponential backoff.\n")
    write(team / "notes" / "other.md", "# Other note\nNothing here about the thing.\n")
    write(team / "divan.toml", '''[corpus]
shared = true
[[collections]]
name = "notes"
path = "notes/*.md"
required = ["title", "status"]
severity = "error"
[[collections]]
name = "everything"
path = "**/*.md"
[check]
private_corpora = ["private"]
[check.severity]
local-path = "error"
private-ip = "error"
''')
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'''[corpora.private]
path = {json.dumps(str(priv))}
[corpora.team]
path = {json.dumps(str(team))}
[profiles.default]
corpora = ["private", "team"]
write = "private"
[profiles.team]
corpora = ["team"]
write = "team"
''')
    cache = tmp_path / "cache"
    env = dict(os.environ, DIVAN_CONFIG=str(cfg), DIVAN_CACHE=str(cache), GIT_AUTHOR_NAME="t",
               GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    env.pop("DIVAN_PROFILE", None)

    def run(*args, cwd=None, env_extra=None, check=False):
        r = subprocess.run([sys.executable, "-m", "divan", *args], capture_output=True, text=True,
                           env={**env, **(env_extra or {})}, cwd=cwd)
        return r

    class W:
        pass

    w = W()
    w.priv, w.team, w.cfg, w.cache, w.env, w.run, w.tmp = priv, team, cfg, cache, env, run, tmp_path
    return w


def jq(r):
    return json.loads(r.stdout)
