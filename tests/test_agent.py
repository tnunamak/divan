"""divan agent setup, against stub `claude` and `codex` binaries that log their arguments."""
import json
import os
import stat
import subprocess
import sys

import pytest
from conftest import minimal_env

STUB = """#!/bin/sh
echo "$0 $@" >> "$STUB_LOG"
if [ "$1 $2" = "plugin list" ] && [ -n "$STUB_LIST" ]; then cat "$STUB_LIST"; fi
if [ -n "$STUB_SAY" ]; then case "$*" in *"$STUB_SAY"*) echo "already added"; exit 1;; esac; fi
if [ -n "$STUB_FAIL" ]; then case "$*" in *"$STUB_FAIL"*) exit 1;; esac; fi
exit ${STUB_EXIT:-0}
"""

PY_STUB = """import os, sys
name = sys.argv[1]
args = sys.argv[2:]
joined = " ".join(args)
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as f:
    f.write(f"{name} {joined}\\n")
if len(args) >= 2 and f"{args[0]} {args[1]}" == "plugin list" and os.environ.get("STUB_LIST"):
    sys.stdout.write(open(os.environ["STUB_LIST"], encoding="utf-8").read())
say = os.environ.get("STUB_SAY", "")
if say and say in joined:
    print("already added")
    sys.exit(1)
fail = os.environ.get("STUB_FAIL", "")
if fail and fail in joined:
    sys.exit(1)
sys.exit(int(os.environ.get("STUB_EXIT", "0") or "0"))
"""


def _write_stub(bin_, name, script_py=None, script_sh=None):
    if os.name == "nt":
        py = bin_ / f"_{name}_stub.py"
        py.write_text(script_py or PY_STUB, encoding="utf-8")
        cmd = bin_ / f"{name}.cmd"
        cmd.write_text(f'@echo off\r\n"{sys.executable}" "{py}" {name} %*\r\n', encoding="utf-8")
        return cmd
    f = bin_ / name
    f.write_text(script_sh or STUB)
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return f


@pytest.fixture
def box(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for n in ("claude", "codex", "agy"):
        _write_stub(bin_, n)
    log = tmp_path / "log"
    log.write_text("")
    codex_home = tmp_path / "codexhome"
    listing = tmp_path / "list.json"
    listing.write_text("[]")

    def run(*args, path=None, extra=None):
        base = minimal_env(tmp_path)
        if path is not None:
            base["PATH"] = path
        elif os.name == "nt":
            base["PATH"] = str(bin_) + os.pathsep + base.get("PATH", "")
        else:
            base["PATH"] = f"{bin_}:/usr/bin:/bin"
        env = {**base,
               "STUB_LOG": str(log), "STUB_LIST": str(listing), "CODEX_HOME": str(codex_home),
               "PYTHONPATH": os.pathsep.join(sys.path),
               **(extra or {})}
        return subprocess.run([sys.executable, "-m", "divan", "agent", "setup", *args], env=env,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)

    class B:
        pass

    b = B()
    b.run, b.log, b.codex_home, b.listing, b.bin = run, log, codex_home, listing, bin_
    b.calls = lambda: [os.path.basename(l.split(" ", 1)[0]).removesuffix(".cmd").removesuffix(".CMD") + " " + l.split(" ", 1)[1].strip() for l in log.read_text().splitlines()]
    return b


def test_json_plan_changes_nothing(box):
    r = box.run("--json")
    assert r.returncode == 0
    plan = json.loads(r.stdout)
    cl = {c["name"]: c for c in plan["clients"]}
    assert [c[1:] for c in cl["claude"]["commands"]] == [
        ["plugin", "marketplace", "add", "tnunamak/divan"], ["plugin", "install", "divan@divan"]]
    assert [c[1:] for c in cl["codex"]["commands"]] == [
        ["plugin", "marketplace", "add", "tnunamak/divan"], ["plugin", "add", "divan@divan"]]
    assert [c[1:] for c in cl["antigravity"]["commands"]] == [
        ["plugin", "install", "https://github.com/tnunamak/divan"]]
    assert plan["fallback"] == "npx skills add tnunamak/divan -g"
    # only the read-only listing ran, never an install
    assert all("install" not in c and " add " not in c for c in box.calls())


def test_setup_without_yes_refuses_non_interactively(box):
    r = box.run()
    assert r.returncode == 1 and "-y" in r.stderr
    assert not any("install" in c for c in box.calls())


def test_setup_runs_each_agents_own_install(box):
    r = box.run("-y")
    assert r.returncode == 0, r.stderr
    calls = [c for c in box.calls() if "plugin list" not in c]
    assert calls == [
        "claude plugin marketplace add tnunamak/divan", "claude plugin install divan@divan",
        "codex plugin marketplace add tnunamak/divan", "codex plugin add divan@divan",
        "agy plugin install https://github.com/tnunamak/divan"]
    assert "npx skills add tnunamak/divan -g" in r.stdout and "/hooks" in r.stdout


def test_setup_is_idempotent(box):
    box.listing.write_text(json.dumps([{"id": "divan@divan", "name": "divan"}]))
    (box.codex_home / "plugins" / "cache" / "divan" / "divan").mkdir(parents=True)
    r = box.run("-y")
    assert r.returncode == 0 and r.stdout.count("already set up") == 3
    assert not any(c.split(" ", 2)[1:2] == ["plugin"] and c.split(" ")[2] != "list" for c in box.calls())


def test_client_flag_limits_and_remove(box):
    r = box.run("-y", "--client", "codex")
    assert r.returncode == 0 and not any(c.startswith("claude") for c in box.calls())
    (box.codex_home / "plugins" / "cache" / "divan" / "divan").mkdir(parents=True)
    box.log.write_text("")
    r = box.run("-y", "--remove", "--client", "codex")
    assert r.returncode == 0
    assert box.calls() == ["codex plugin remove divan@divan", "codex plugin marketplace remove divan"]


def test_missing_agent_is_skipped_and_named_missing_is_an_error(box):
    ext = ".cmd" if os.name == "nt" else ""
    (box.bin / f"codex{ext}").unlink()
    (box.bin / f"agy{ext}").unlink()
    r = box.run("--status", path=str(box.bin))
    assert "codex: not installed on this machine" in r.stdout and "antigravity: not installed" in r.stdout
    r = box.run("-y", "--client", "codex", path=str(box.bin))
    assert r.returncode == 2 and "not found" in r.stderr


def test_antigravity_alone_and_remove(box):
    r = box.run("-y", "--client", "antigravity")
    assert r.returncode == 0
    assert [c for c in box.calls() if "list" not in c] == ["agy plugin install https://github.com/tnunamak/divan"]
    box.log.write_text("")
    box.listing.write_text(json.dumps([{"name": "divan"}]))
    r = box.run("-y", "--remove", "--client", "antigravity")
    assert r.returncode == 0
    assert [c for c in box.calls() if "list" not in c] == ["agy plugin uninstall divan"]


def test_failed_install_reports_and_exits_nonzero(box):
    r = box.run("-y", extra={"STUB_EXIT": "1"})
    assert r.returncode == 1 and "failed" in r.stderr


def test_status_changes_nothing(box):
    r = box.run("--status")
    assert r.returncode == 0 and "claude: divan plugin not installed" in r.stdout
    assert not any("install" in c or " add " in c for c in box.calls())


def test_codex_trust_warning_at_install_status_and_json(box):
    r = box.run("-y", "--client", "codex")
    assert "inactive until you approve them" in r.stdout and "/hooks" in r.stdout
    (box.codex_home / "plugins" / "cache" / "divan" / "divan").mkdir(parents=True)
    r = box.run("--status", "--client", "codex")
    assert "/hooks" in r.stdout and "inactive until you approve" in r.stdout
    plan = json.loads(box.run("--json", "--client", "codex").stdout)
    assert "/hooks" in plan["clients"][0]["notice"]
    # not installed: no warning in status; antigravity has no trust step
    r = box.run("--status", "--client", "antigravity")
    assert "/hooks" not in r.stdout
    r = box.run("-y", "--client", "antigravity")
    assert "/hooks" not in r.stdout


def _mutations(box):
    return [c for c in box.calls() if " list" not in c]


def test_remove_cleans_up_a_marketplace_left_by_a_failed_install(box):
    r = box.run("-y", "--client", "claude", extra={"STUB_FAIL": "plugin install"})
    assert r.returncode == 1
    box.log.write_text("")
    r = box.run("-y", "--remove", "--client", "claude")
    assert r.returncode == 0, r.stderr
    assert _mutations(box) == ["claude plugin marketplace remove divan"]
    box.log.write_text("")
    r = box.run("-y", "--remove", "--client", "claude")           # the record is gone: nothing left to do
    assert _mutations(box) == [] and "already removed" in r.stdout


def test_remove_never_touches_a_marketplace_that_was_already_there(box):
    r = box.run("-y", "--client", "claude", extra={"STUB_SAY": "marketplace add"})
    assert r.returncode == 0, r.stderr
    box.listing.write_text(json.dumps([{"id": "divan@divan"}]))
    box.log.write_text("")
    r = box.run("-y", "--remove", "--client", "claude")
    assert r.returncode == 0
    assert _mutations(box) == ["claude plugin uninstall divan@divan"]


def test_remove_with_no_record_and_nothing_installed_does_nothing(box):
    r = box.run("-y", "--remove")
    assert r.returncode == 0 and _mutations(box) == []


def test_setup_records_what_it_added(box):
    box.run("-y", "--client", "claude")
    rec = json.loads((box.log.parent / ".local" / "state" / "divan" / "agent-setup.json").read_text())
    assert rec == {"claude": ["marketplace", "plugin"]}


def test_remove_leaves_a_plugin_installed_by_hand(box):
    box.listing.write_text(json.dumps([{"id": "divan@divan", "name": "divan"}]))
    (box.codex_home / "plugins" / "cache" / "divan" / "divan").mkdir(parents=True)
    r = box.run("-y", "--remove")
    assert r.returncode == 0, r.stderr
    assert _mutations(box) == []
    assert r.stdout.count("left alone") == 3


def test_an_ambiguous_already_reply_is_not_recorded_as_ours(box):
    # exit 0 but the text says "already": success, yet divan does not claim it
    _write_stub(
        box.bin, "claude",
        script_py=(
            'import os, sys\n'
            'joined = " ".join(sys.argv[2:])\n'
            'with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as f: f.write(f"claude {joined}\\n")\n'
            'if "marketplace add" in joined: print("already there, nothing to do")\n'
            'sys.exit(0)\n'
        ),
        script_sh='#!/bin/sh\necho "claude $*" >> "$STUB_LOG"\ncase "$*" in *"marketplace add"*) echo "already there, nothing to do";; esac\nexit 0\n',
    )
    r = box.run("-y", "--client", "claude")
    assert r.returncode == 0, r.stderr
    rec = json.loads((box.log.parent / ".local" / "state" / "divan" / "agent-setup.json").read_text())
    assert rec == {"claude": ["plugin"]}


def test_nonzero_exit_with_an_unrelated_already_is_a_failure(box):
    _write_stub(box.bin, "claude",
                script_py='import sys; print("disk already full", file=sys.stderr); sys.exit(1)\n',
                script_sh='#!/bin/sh\necho "disk already full" >&2\nexit 1\n')
    r = box.run("-y", "--client", "claude")
    assert r.returncode == 1 and "failed" in r.stderr


def test_two_setups_racing_on_one_ledger_keep_every_record(box, tmp_path):
    code = ("import sys;from divan import agent\n"
            "for i in range(40): assert agent.mark_owned(sys.argv[1], f'k{i}')\n")
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path / "st")}
    ps = [subprocess.Popen([sys.executable, "-c", code, c], env=env) for c in ("c1", "c2", "c3")]
    assert all(p.wait() == 0 for p in ps)
    rec = json.loads((tmp_path / "st" / "divan" / "agent-setup.json").read_text())
    assert {c: sorted(v) for c, v in rec.items()} == {c: sorted(f"k{i}" for i in range(40)) for c in ("c1", "c2", "c3")}


def test_a_state_folder_that_cannot_be_locked_stops_setup_before_any_cli_call(box, tmp_path):
    blocked = tmp_path / "ro"
    blocked.write_text("a file where the state folder should be")
    r = box.run("-y", "--client", "claude", extra={"XDG_STATE_HOME": str(blocked)})
    assert r.returncode == 2
    assert "divan could not lock its state folder" in r.stderr and "nothing was changed" in r.stderr
    assert str(blocked / "divan") in r.stderr
    assert not any("install" in c or " add " in c or "remove" in c for c in box.calls())


def test_lock_failure_also_stops_remove(box, tmp_path):
    state = tmp_path / "st4" / "divan"
    state.mkdir(parents=True)
    (state / "agent-setup.json").write_text(json.dumps({"claude": ["marketplace", "plugin"]}))
    (state / "agent-setup.json.lock").mkdir()      # opening the lock file fails with an OSError
    box.listing.write_text(json.dumps([{"id": "divan@divan"}]))
    r = box.run("-y", "--remove", "--client", "claude", extra={"XDG_STATE_HOME": str(tmp_path / "st4")})
    assert r.returncode == 2 and "could not lock its state folder" in r.stderr
    assert not any("uninstall" in c or "remove" in c for c in box.calls())


def test_an_unwritable_ledger_file_warns_but_the_install_goes_ahead(box, tmp_path):
    state = tmp_path / "st2" / "divan"
    state.mkdir(parents=True)
    (state / "agent-setup.json").mkdir()          # the lock works; saving the record cannot
    r = box.run("-y", "--client", "claude", extra={"XDG_STATE_HOME": str(tmp_path / "st2")})
    assert r.returncode == 0, r.stderr
    assert "divan could not record that it installed claude marketplace; `--remove` will leave it" in r.stderr
    assert "claude plugin install divan@divan" in box.calls()


def test_a_failed_install_exits_nonzero_even_when_the_record_cannot_be_saved(box, tmp_path):
    state = tmp_path / "st3" / "divan"
    state.mkdir(parents=True)
    (state / "agent-setup.json").mkdir()
    r = box.run("-y", "--client", "claude", extra={"XDG_STATE_HOME": str(tmp_path / "st3"), "STUB_FAIL": "plugin install"})
    assert r.returncode == 1


SLOW_CLAUDE = """#!/bin/sh
# a fake claude that keeps its own state, is slow, and records when each call starts and ends
case "$*" in
  "plugin list"*) echo "list $PPID" >> "$STUB_LOG"; cat "$STUB_LIST"; exit 0;;
esac
echo "start $PPID $*" >> "$STUB_LOG"
sleep 0.6
case "$*" in
  *"marketplace add"*) if grep -q m "$STUB_STATE" 2>/dev/null; then echo "already added"; echo "end $PPID" >> "$STUB_LOG"; exit 1; fi; echo m >> "$STUB_STATE";;
  *"plugin install"*) echo p >> "$STUB_STATE";;
esac
echo "end $PPID" >> "$STUB_LOG"
exit 0
"""


SLOW_CLAUDE_PY = """import os, sys, time
args = sys.argv[2:]
joined = " ".join(args)
ppid = os.environ.get("TEST_RUN") or str(os.getppid())
if joined.startswith("plugin list"):
    with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as f:
        f.write(f"list {ppid}\\n")
    sys.stdout.write(open(os.environ["STUB_LIST"], encoding="utf-8").read())
    sys.exit(0)
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as f:
    f.write(f"start {ppid} {joined}\\n")
time.sleep(0.6)
st = os.environ["STUB_STATE"]
if "marketplace add" in joined:
    if os.path.exists(st) and "m" in open(st, encoding="utf-8").read():
        print("already added")
        with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as f:
            f.write(f"end {ppid}\\n")
        sys.exit(1)
    with open(st, "a", encoding="utf-8") as f:
        f.write("m\\n")
elif "plugin install" in joined:
    with open(st, "a", encoding="utf-8") as f:
        f.write("p\\n")
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as f:
    f.write(f"end {ppid}\\n")
sys.exit(0)
"""


def test_concurrent_setups_are_serialized_and_the_ledger_matches_the_cli(box, tmp_path):
    _write_stub(box.bin, "claude", script_py=SLOW_CLAUDE_PY, script_sh=SLOW_CLAUDE)
    state = tmp_path / "cli-state"
    base = minimal_env(tmp_path)
    base["PATH"] = (str(box.bin) + os.pathsep + base.get("PATH", "")) if os.name == "nt" else f"{box.bin}:/usr/bin:/bin"
    env = {**base, "STUB_LOG": str(box.log),
           "STUB_LIST": str(box.listing), "STUB_STATE": str(state), "CODEX_HOME": str(box.codex_home),
           "PYTHONPATH": os.pathsep.join(sys.path)}
    cmd = [sys.executable, "-m", "divan", "agent", "setup", "-y", "--client", "claude"]
    p1 = subprocess.Popen(cmd, env={**env, "TEST_RUN": "run1"}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    import time as _t
    _t.sleep(0.3)                       # the first run is inside its first slow CLI call
    p2 = subprocess.Popen(cmd, env={**env, "TEST_RUN": "run2"}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    o1, e1 = p1.communicate(timeout=60)
    o2, e2 = p2.communicate(timeout=60)
    assert p1.returncode == 0 and p2.returncode == 0, (e1, e2)
    events = [l.split()[:2] for l in box.log.read_text().splitlines() if not l.startswith("list")]
    in_flight = 0
    for kind, _pid in events:
        in_flight += 1 if kind == "start" else -1
        assert in_flight <= 1, "two agent CLI calls overlapped"
    runs = []                           # the divan process behind each call, in order
    for _kind, pid in events:
        if not runs or runs[-1] != pid:
            runs.append(pid)
    assert len(runs) == 2, f"the two runs' calls interleaved: {runs}"   # all of one run's calls, then the other's
    ledger = json.loads((tmp_path / ".local" / "state" / "divan" / "agent-setup.json").read_text())
    assert state.read_text().split() == ["m", "p", "p"]               # what the fake CLI ended up with
    assert ledger == {"claude": ["marketplace", "plugin"]}


def test_a_second_setup_gives_up_after_the_lock_timeout(box, tmp_path):
    from divan.tomledit import locked
    from pathlib import Path
    base = minimal_env(tmp_path)
    base["PATH"] = (str(box.bin) + os.pathsep + base.get("PATH", "")) if os.name == "nt" else f"{box.bin}:/usr/bin:/bin"
    env = {**base, "STUB_LOG": str(box.log),
           "STUB_LIST": str(box.listing), "CODEX_HOME": str(box.codex_home), "DIVAN_SETUP_LOCK_TIMEOUT": "0.4",
           "PYTHONPATH": os.pathsep.join(sys.path)}
    with locked(Path(tmp_path / ".local" / "state" / "divan" / "agent-setup.json")):
        r = subprocess.run([sys.executable, "-m", "divan", "agent", "setup", "-y", "--client", "claude"],
                           env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 2 and "another divan process" in r.stderr
    assert not any("install" in c or " add " in c for c in box.calls())


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_setup_makes_an_old_open_state_folder_private(box, tmp_path):
    d = tmp_path / ".local" / "state" / "divan" / "hooks"
    d.mkdir(parents=True)
    d.chmod(0o775)
    r = box.run("-y")
    assert r.returncode == 0, r.stderr
    assert "Made" in r.stdout and (d.stat().st_mode & 0o777) == 0o700


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_setup_declined_leaves_the_state_folder_alone(box, tmp_path):
    d = tmp_path / ".local" / "state" / "divan" / "hooks"
    d.mkdir(parents=True)
    d.chmod(0o775)
    r = box.run()
    assert r.returncode == 1 and (d.stat().st_mode & 0o777) == 0o775


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_setup_with_nothing_to_install_still_repairs_the_state_folder(box, tmp_path):
    box.listing.write_text(json.dumps([{"id": "divan@divan", "name": "divan"}]))
    (box.codex_home / "plugins" / "cache" / "divan" / "divan").mkdir(parents=True)
    d = tmp_path / ".local" / "state" / "divan" / "hooks"
    d.mkdir(parents=True)
    d.chmod(0o775)
    r = box.run("-y")
    assert r.stdout.count("already set up") == 3 and "Made" in r.stdout
    assert (d.stat().st_mode & 0o777) == 0o700
