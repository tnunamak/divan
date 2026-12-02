"""The plugin manifests and hook configs must stay valid and call only `divan hook`."""
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
EVENTS = {"SessionStart", "PreToolUse", "PostToolUse", "PreCompact", "Stop"}


def load(rel):
    return json.loads((ROOT / rel).read_text())


def test_marketplaces_name_the_plugin():
    claude = load(".claude-plugin/marketplace.json")
    codex = load(".agents/plugins/marketplace.json")
    assert claude["name"] == codex["name"] == "divan"
    assert claude["plugins"][0]["name"] == codex["plugins"][0]["name"] == "divan"


def test_codex_has_no_root_plugin_json():
    # Codex skips hooks when a root plugin.json is present.
    assert not (ROOT / "plugin.json").exists()


@pytest.mark.parametrize("agent,manifest", [("claude", ".claude-plugin/plugin.json"), ("codex", ".codex-plugin/plugin.json")])
def test_hooks_config(agent, manifest):
    m = load(manifest)
    assert m["skills"] == "./skills/"
    assert m["hooks"] == f"./hooks/{agent}.json"
    cfg = load(f"hooks/{agent}.json")["hooks"]
    assert set(cfg) == EVENTS
    for event, groups in cfg.items():
        for g in groups:
            for h in g["hooks"]:
                cmd = h["command"]
                assert cmd.startswith("command -v divan >/dev/null 2>&1 || exit 0; ")
                assert cmd.endswith(f"exec divan hook {agent} {event}")


def test_skill_single_source():
    link = ROOT / "src/divan/SKILL.md"
    assert link.is_symlink()
    assert link.resolve() == (ROOT / "skills/divan/SKILL.md").resolve()


def test_antigravity_manifest_and_hooks():
    m = load(".antigravity-plugin/plugin.json")
    assert m["name"] == "divan" and m["skills"] == "./skills/"
    hooks = load("hooks.json")["divan"]  # Antigravity reads hooks.json at the plugin root only
    assert set(hooks) == {"SessionStart", "PreToolUse", "PostToolUse", "Stop"}  # no pre-compaction event
    for event, entries in hooks.items():
        for e in entries:
            hs = e["hooks"] if event in ("PreToolUse", "PostToolUse") else [e]
            for h in hs:
                assert h["command"].endswith(f"exec divan hook antigravity {event}")
                assert h["command"].startswith("command -v divan >/dev/null 2>&1 || exit 0; ")
    assert hooks["PreToolUse"][0]["matcher"] == "search_web|read_url_content"


@pytest.mark.skipif(not __import__("shutil").which("agy"), reason="agy not installed")
def test_antigravity_validate(tmp_path):
    import json as j
    import os
    import subprocess
    r = subprocess.run(["agy", "plugin", "validate", str(ROOT), "--json"], capture_output=True, text=True,
                       env={**os.environ, "HOME": str(tmp_path)})
    report = j.loads(r.stdout)
    assert r.returncode == 0, r.stdout
    assert report["components"]["hooks"] == 1 and report["components"]["skills"] == 1
    # the only warning allowed is the contributor AGENTS.md at the repo root
    assert all(f["severity"] == "note" or "AGENTS.md" in f["file"] for f in report["findings"])
