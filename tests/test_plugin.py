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
