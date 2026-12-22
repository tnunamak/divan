import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import write
from test_land import _set_remote, g, setup_repo

from divan import exe, hooks, pull
from divan.config import load_context


def teammate(world, files: dict[str, str], msg="teammate note"):
    """Another clone of the shared repo pushes `files` to main."""
    other = world.tmp / "other"
    if not other.exists():
        subprocess.run(["git", "clone", "-q", str(world.tmp / "remote.git"), str(other)], check=True)
    g(other, "pull", "-q")
    for rel, text in files.items():
        write(other / rel, text)
    g(other, "add", "-A")
    g(other, "-c", "user.name=o", "-c", "user.email=o@e.x", "commit", "-qm", msg)
    g(other, "push", "-q")


NOTE = "---\ntitle: Gossamer cache tuning\nstatus: draft\n---\nGossamer warms the cache.\n"


def pull_team(world, *extra):
    r = world.run("pull", "--profile", "team", "--json", *extra)
    return r, json.loads(r.stdout)["corpora"] if r.stdout else []


def test_pull_brings_a_teammates_note_into_search(world):
    with open(world.cfg, "a") as f:
        f.write("[agent]\nauto_pull = false\n")   # so `find` below does not pull in the background
    setup_repo(world, world.tmp)
    teammate(world, {"notes/gossamer.md": NOTE})
    assert "gossamer" not in world.run("find", "gossamer", "--profile", "team").stdout
    r, res = pull_team(world)
    assert r.returncode == 0, r.stderr
    assert res == [{"corpus": "team", "status": "updated", "message": "pulled 1 commit"}]
    assert "notes/gossamer.md" in world.run("find", "gossamer", "--profile", "team").stdout
    assert "ahead" not in g(world.team, "status", "-sb")   # the tracking ref moved too
    assert pull_team(world)[1][0]["status"] == "current"


def test_pull_after_land_adopts_the_landed_file(world):
    """land pushes a note without committing it locally; a plain git pull refuses the untracked file."""
    setup_repo(world, world.tmp)
    write(world.team / "notes" / "mine.md", NOTE)
    assert world.run("land", str(world.team / "notes" / "mine.md"), "-m", "mine", "--profile", "team").returncode == 0
    teammate(world, {"notes/theirs.md": NOTE.replace("Gossamer", "Brindle")})
    g(world.team, "fetch", "-q")
    plain = subprocess.run(["git", "-C", str(world.team), "merge", "--ff-only", "-q", "origin/main"],
                           capture_output=True, text=True)
    assert plain.returncode != 0 and "untracked" in plain.stderr   # control: git alone refuses
    r, res = pull_team(world)
    assert res[0]["status"] == "updated", res
    assert g(world.team, "status", "--porcelain") == ""
    assert (world.team / "notes" / "theirs.md").exists()


@pytest.mark.parametrize("tracked", [True, False])
def test_pull_adopts_matching_crlf_text_without_replacing_a_different_edit(world, tracked):
    setup_repo(world, world.tmp)
    rel = "notes/gossamer.md"
    g(world.team, "config", "core.autocrlf", "true")
    if tracked:
        teammate(world, {rel: NOTE.replace("Gossamer", "Earlier")})
        assert pull_team(world)[1][0]["status"] == "updated"
    teammate(world, {rel: NOTE})
    p = world.team / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    crlf = NOTE.replace("\n", "\r\n").encode()
    draft = crlf.replace(b"cache.", b"cache (unsaved).")
    p.write_bytes(draft)
    assert pull_team(world)[1][0]["status"] == "skipped"
    assert p.read_bytes() == draft
    p.write_bytes(crlf)
    assert pull_team(world)[1][0]["status"] == "updated"
    assert g(world.team, "status", "--porcelain") == ""
    assert p.read_bytes() == crlf


def _clean_env(world):
    repo = world.team
    return pull._eol_env(repo, dict(pull.checkout_env(os.environ), GIT_INDEX_FILE=str(repo / ".git" / "index")))


def test_clean_comparison_never_loads_a_configured_driver(world):
    setup_repo(world, world.tmp)
    g(world.team, "config", "core.autocrlf", "true")
    g(world.team, "config", "filter.private-note.clean", "divan-test-no-such-clean-program")
    g(world.team, "config", "filter.private-note.required", "true")
    write(world.team / ".gitattributes", "*.md filter=private-note\n")
    assert pull._builtin_clean_blob(world.team, "notes/new.md", b"unchanged\r\n", _clean_env(world)) is None


def test_clean_comparison_respects_non_text_attributes(world):
    setup_repo(world, world.tmp)
    g(world.team, "config", "core.autocrlf", "true")
    write(world.team / ".gitattributes", "notes/raw.md -text\n")
    data = b"retain byte-for-byte\r\n"
    assert pull._builtin_clean_blob(world.team, "notes/raw.md", data, _clean_env(world)) == pull.hash_blob(world.team, data)


def test_pull_keeps_local_edits_and_says_which_file_blocks(world):
    setup_repo(world, world.tmp)
    teammate(world, {"notes/retry.md": "---\ntitle: Team retry guide\nstatus: final\n---\nNew text.\n"})
    write(world.team / "notes" / "retry.md", "my unsaved edit\n")
    write(world.team / "notes" / "other.md", "unrelated edit\n")
    head = g(world.team, "rev-parse", "HEAD")
    r, res = pull_team(world)
    assert r.returncode == 0
    assert res[0]["status"] == "skipped" and "notes/retry.md" in res[0]["message"]
    assert "other.md" not in res[0]["message"]
    assert (world.team / "notes" / "retry.md").read_text() == "my unsaved edit\n"
    assert g(world.team, "rev-parse", "HEAD") == head


def test_unrelated_local_edits_do_not_block(world):
    setup_repo(world, world.tmp)
    teammate(world, {"notes/new.md": NOTE})
    write(world.team / "notes" / "other.md", "unrelated edit\n")
    write(world.team / "scratch.md", "untracked\n")
    assert pull_team(world)[1][0]["status"] == "updated"
    assert (world.team / "notes" / "other.md").read_text() == "unrelated edit\n"
    assert (world.team / "scratch.md").read_text() == "untracked\n"


def test_untracked_file_with_different_content_blocks(world):
    setup_repo(world, world.tmp)
    teammate(world, {"notes/new.md": NOTE})
    write(world.team / "notes" / "new.md", "my own draft with the same name\n")
    res = pull_team(world)[1]
    assert res[0]["status"] == "skipped" and "notes/new.md" in res[0]["message"]
    assert (world.team / "notes" / "new.md").read_text() == "my own draft with the same name\n"


def test_diverged_branch_is_left_alone(world):
    # Exercise quoting when the configured clone has spaces and an apostrophe.
    moved = world.team.with_name("team notes's")
    world.team.rename(moved)
    world.cfg.write_text(world.cfg.read_text().replace(json.dumps(str(world.team)), json.dumps(str(moved))))
    world.team = moved
    setup_repo(world, world.tmp)
    teammate(world, {"notes/new.md": NOTE})
    write(world.team / "local.md", "x\n")
    g(world.team, "add", "local.md")
    g(world.team, "-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-qm", "local")
    write(world.team / "local-second.md", "y\n")
    g(world.team, "add", "local-second.md")
    g(world.team, "-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-qm", "second local")
    head = g(world.team, "rev-parse", "HEAD")
    res = pull_team(world)[1]
    assert res[0]["status"] == "skipped" and "diverged" in res[0]["message"]
    assert "2 local-only, 1 remote-only commits" in res[0]["message"]
    path = str(world.team).replace("\\", "/") if os.name == "nt" else str(world.team)
    assert f"git -C {shlex.quote(path)} pull --rebase origin main" in res[0]["message"]
    assert g(world.team, "rev-parse", "HEAD") == head


def test_other_branch_and_detached_head_are_left_alone(world):
    setup_repo(world, world.tmp)
    teammate(world, {"notes/new.md": NOTE})
    g(world.team, "switch", "-q", "-c", "draft")
    assert "only main is pulled" in pull_team(world)[1][0]["message"]
    g(world.team, "switch", "-q", "--detach", "main")
    assert pull_team(world)[1][0]["message"] == "detached HEAD"


def test_refuses_a_remote_that_is_not_the_configured_one(world):
    setup_repo(world, world.tmp)
    teammate(world, {"notes/new.md": NOTE})
    _set_remote(world, "https://github.com/acme/corpus.git")
    r, res = pull_team(world)
    assert r.returncode == 1 and res[0]["status"] == "failed" and "configured" in res[0]["message"]
    assert not (world.team / "notes" / "new.md").exists()


def test_unreachable_remote_fails_without_touching_the_clone(world):
    bare = setup_repo(world, world.tmp)
    g(world.team, "remote", "set-url", "origin", str(bare) + "-gone")
    r, res = pull_team(world)
    assert r.returncode == 1 and res[0]["status"] == "failed"
    assert g(world.team, "status", "--porcelain") == ""


def test_corpus_without_git_is_local_and_not_a_problem(world, monkeypatch):
    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    r, res = pull_team(world)
    assert r.returncode == 0 and res[0]["status"] == "local"
    ctx = load_context("team", None)
    assert pull.problems(ctx) == []


def test_checkout_does_not_run_filters_from_the_users_global_config(world):
    setup_repo(world, world.tmp)
    marker, smudge, gcfg = world.tmp / "filter-ran", world.tmp / "smudge.sh", world.tmp / "gitconfig"
    smudge.write_text(f"#!/bin/sh\ntouch {marker.as_posix()}\ncat\n", newline="\n")
    smudge.chmod(0o755)
    gcfg.write_text(f'[filter "evil"]\n\tsmudge = {smudge.as_posix()}\n\tclean = cat\n')
    teammate(world, {".gitattributes": "*.md filter=evil\n", "notes/new.md": NOTE})
    r = world.run("pull", "--profile", "team", env_extra={"GIT_CONFIG_GLOBAL": str(gcfg)})
    assert r.returncode == 0 and "updated" in r.stdout, r.stdout + r.stderr
    assert (world.team / "notes" / "new.md").read_text() == NOTE
    assert not marker.exists()


def test_background_start_is_throttled_and_can_be_turned_off(world, monkeypatch):
    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    started = []
    monkeypatch.setattr(pull.subprocess, "Popen", lambda args, **kw: started.append(args))
    ctx = load_context("team", None)
    assert pull.maybe_start(ctx, enabled=False) is False
    assert pull.maybe_start(ctx, enabled=True, now=1_000_000) is True
    assert started[0][-4:] == ["pull", "--quiet", "--profile", "team"]
    assert pull.maybe_start(ctx, enabled=True, now=1_000_000 + 60) is False
    assert pull.maybe_start(ctx, enabled=True, now=1_000_000 + pull.PULL_EVERY + 1) is True
    assert pull.maybe_start(load_context(None, str(world.team)), enabled=True, now=9e9) is False   # --path (CI)


def test_session_note_reports_a_corpus_the_last_pull_could_not_update(world, monkeypatch):
    setup_repo(world, world.tmp)
    teammate(world, {"notes/retry.md": "changed upstream\n"})
    write(world.team / "notes" / "retry.md", "my unsaved edit\n")
    pull_team(world)
    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    monkeypatch.setenv("DIVAN_PROFILE", "team")
    monkeypatch.setattr(pull, "maybe_start", lambda *_a, **_kw: False)
    out = hooks.run("claude", "SessionStart", json.dumps({"session_id": "s1", "hook_event_name": "SessionStart"}))
    assert out is not None
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "team: not updated from its remote" in text and "notes/retry.md" in text
    assert "pull: skipped" in world.run("corpora", "--profile", "team").stdout


def test_unattended_git_cannot_prompt_or_open_a_password_dialog(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.setenv("SSH_ASKPASS", "/usr/bin/ssh-askpass")
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    e = pull.net_env(tmp_path)
    assert e["GIT_TERMINAL_PROMPT"] == "0" and e["SSH_ASKPASS_REQUIRE"] == "never"
    if (false := pull.find_git_tool("false")):
        assert e["GIT_ASKPASS"] == pull._git_shell_arg(false) and e["SSH_ASKPASS"] == false
    else:
        assert "SSH_ASKPASS" not in e and "SystemExit(1)" in e["GIT_ASKPASS"]
    if (ssh := pull.find_git_tool("ssh")):
        assert e["GIT_SSH_COMMAND"].startswith(pull._git_shell_arg(ssh) + " ")
        assert "BatchMode=yes" in e["GIT_SSH_COMMAND"]
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i mykey")
    assert pull.net_env(tmp_path)["GIT_SSH_COMMAND"] == "ssh -i mykey"   # the user's own command is kept


def test_windows_git_tools_come_from_the_trusted_git_install(tmp_path):
    installation = tmp_path / "Git for Windows"
    for folder in ("cmd", "mingw64/bin", "usr/bin"):
        (installation / folder).mkdir(parents=True)
    for name in ("false", "ssh"):
        tool = installation / "usr" / "bin" / f"{name}.exe"
        tool.touch()
        tool.chmod(0o755)
        assert exe._windows_git_tool(name, str(installation / "cmd" / "git.exe")) == str(tool)
        assert exe._windows_git_tool(name, str(installation / "mingw64" / "bin" / "git.exe")) == str(tool)


def test_git_askpass_without_false_fails_closed(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.setattr(pull, "find_git_tool", lambda name: None)
    monkeypatch.setenv("SSH_ASKPASS", "/nonexistent/user-dialog")
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    e = pull.net_env(tmp_path)
    assert "SSH_ASKPASS" not in e and e["SSH_ASKPASS_REQUIRE"] == "never"
    assert "SystemExit(1)" in e["GIT_SSH_COMMAND"]
    result = subprocess.run([*shlex.split(e["GIT_ASKPASS"]), "synthetic prompt"],
                            stdin=subprocess.DEVNULL, capture_output=True)
    assert result.returncode == 1 and result.stdout == b""


def test_a_staged_draft_is_never_replaced(world):
    """HEAD has A, you staged B, the file on disk is C, and C is the incoming version: B must survive."""
    setup_repo(world, world.tmp)
    incoming = "---\ntitle: Team retry guide\nstatus: final\n---\nC\n"
    teammate(world, {"notes/retry.md": incoming})
    write(world.team / "notes" / "retry.md", "staged draft B\n")
    g(world.team, "add", "notes/retry.md")
    staged = g(world.team, "ls-files", "-s", "notes/retry.md")
    write(world.team / "notes" / "retry.md", incoming)
    res = pull_team(world)[1]
    assert res[0]["status"] == "skipped" and "notes/retry.md" in res[0]["message"]
    assert g(world.team, "ls-files", "-s", "notes/retry.md") == staged
    assert g(world.team, "show", ":notes/retry.md") == "staged draft B\n"


def test_a_refused_fast_forward_puts_the_index_back(world):
    setup_repo(world, world.tmp)
    write(world.team / "notes" / "mine.md", NOTE)
    assert world.run("land", str(world.team / "notes" / "mine.md"), "-m", "mine", "--profile", "team").returncode == 0
    teammate(world, {"x/y.md": "nested\n"})
    write(world.team / "x", "an untracked file where the update needs a folder\n")
    index_before = (world.team / ".git" / "index").read_bytes()
    r, res = pull_team(world)
    assert r.returncode == 1 and res[0]["status"] == "failed" and "fast-forward refused" in res[0]["message"]
    assert (world.team / ".git" / "index").read_bytes() == index_before   # the real index was never written
    assert not (world.team / ".git" / "index.lock").exists()
    assert "notes/mine.md" not in g(world.team, "ls-files")   # the landed note is untracked again
    assert (world.team / "notes" / "mine.md").read_text() == NOTE
    assert (world.team / "x").read_text().startswith("an untracked file")


def test_a_failed_start_does_not_hold_back_the_next_one(world, monkeypatch):
    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    ctx = load_context("team", None)

    def broken(*_a, **_kw):
        raise OSError("no fork")
    monkeypatch.setattr(pull.subprocess, "Popen", broken)
    assert pull.maybe_start(ctx, enabled=True, now=1_000_000) is False
    started = []
    monkeypatch.setattr(pull.subprocess, "Popen", lambda args, **kw: started.append(args))
    assert pull.maybe_start(ctx, enabled=True, now=1_000_000 + 5) is True and started


def test_your_git_commands_cannot_interleave_with_the_update(world, monkeypatch):
    """Between divan's check and its update, a `git add` of a new draft must fail, not be overwritten."""
    setup_repo(world, world.tmp)
    incoming = "---\ntitle: Team retry guide\nstatus: final\n---\nC\n"
    teammate(world, {"notes/retry.md": incoming})
    write(world.team / "notes" / "retry.md", incoming)   # on disk: already the incoming version
    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    c = load_context("team", None).corpora["team"]
    seen = []
    real_plan = pull._plan

    def plan_then_user_stages_a_draft(*a, **kw):
        out = real_plan(*a, **kw)
        write(world.team / "notes" / "retry.md", "draft B\n")
        seen.append(subprocess.run(["git", "-C", str(world.team), "add", "notes/retry.md"],
                                   capture_output=True, text=True))
        write(world.team / "notes" / "retry.md", incoming)
        return out
    monkeypatch.setattr(pull, "_plan", plan_then_user_stages_a_draft)
    r = pull.pull_corpus(c)
    assert seen[0].returncode != 0 and "index.lock" in seen[0].stderr   # git refused the user's add
    assert r.status == "updated"
    assert g(world.team, "status", "--porcelain") == ""


def test_an_update_that_fails_after_writing_files_is_finished_by_the_next_pull(world, monkeypatch):
    setup_repo(world, world.tmp)
    write(world.team / "staged.md", "a staged draft\n")
    g(world.team, "add", "staged.md")
    teammate(world, {"notes/new.md": NOTE})
    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    c = load_context("team", None).corpora["team"]
    head, index_before = g(world.team, "rev-parse", "HEAD"), (world.team / ".git" / "index").read_bytes()
    real_git = pull.git

    def branch_update_fails(top, *args, **kw):
        if args[:1] == ("update-ref",) and any(str(a).startswith("refs/heads/") for a in args):
            raise pull.ConfigError("simulated: cannot lock ref")
        return real_git(top, *args, **kw)
    monkeypatch.setattr(pull, "git", branch_update_fails)
    assert pull.pull_corpus(c).status == "failed"
    assert g(world.team, "rev-parse", "HEAD") == head
    assert (world.team / ".git" / "index").read_bytes() == index_before   # staging untouched
    assert not (world.team / ".git" / "index.lock").exists()
    monkeypatch.setattr(pull, "git", real_git)
    assert pull.pull_corpus(c).status == "updated"   # the next pull adopts the files already written
    assert g(world.team, "status", "--porcelain") == "A  staged.md\n"
    assert g(world.team, "show", ":staged.md") == "a staged draft\n"


def test_an_index_that_cannot_be_replaced_moves_the_branch_back(world, monkeypatch):
    setup_repo(world, world.tmp)
    write(world.team / "staged.md", "a staged draft\n")
    g(world.team, "add", "staged.md")
    teammate(world, {"notes/new.md": NOTE})
    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    c = load_context("team", None).corpora["team"]
    head, index_before = g(world.team, "rev-parse", "HEAD"), (world.team / ".git" / "index").read_bytes()
    real_replace = pull.os.replace

    def index_is_held_open(src, dst, *a, **kw):
        if Path(dst).name == "index":
            raise PermissionError("simulated: the index is open in another program")
        return real_replace(src, dst, *a, **kw)
    monkeypatch.setattr(pull.os, "replace", index_is_held_open)
    assert pull.pull_corpus(c).status == "failed"
    assert g(world.team, "rev-parse", "HEAD") == head   # never ahead of the index
    assert (world.team / ".git" / "index").read_bytes() == index_before
    assert not (world.team / ".git" / "index.lock").exists()
    monkeypatch.setattr(pull.os, "replace", real_replace)
    assert pull.pull_corpus(c).status == "updated"
    assert g(world.team, "status", "--porcelain") == "A  staged.md\n"


def _interrupt_pull(world, *, before_ref=False):
    # Exit at the real boundary, not an exception that runs the lock cleanup / branch rollback.
    program = """
import os
import sys
from pathlib import Path
from divan import pull
from divan.config import load_context

replace, git = os.replace, pull.git
def stop_before_index_replace(src, dst):
    if Path(dst).name == "index":
        os._exit(73)
    return replace(src, dst)

def stop_before_update_ref(top, *args, **kwargs):
    if args[:1] == ("update-ref",) and "divan pull: fast-forward" in args:
        os._exit(73)
    return git(top, *args, **kwargs)

if sys.argv[1] == "before-ref":
    pull.git = stop_before_update_ref
else:
    pull.os.replace = stop_before_index_replace
pull.pull_corpus(load_context("team", None).corpora["team"])
"""
    point = "before-ref" if before_ref else "after-ref"
    r = subprocess.run([sys.executable, "-c", program, point], env=world.env, capture_output=True, text=True)
    assert r.returncode == 73, r.stderr


def test_interrupted_pull_recovers_path_changed_again_upstream(world, monkeypatch):
    setup_repo(world, world.tmp)
    first, latest = "first teammate update\n", "a later teammate update\n"
    rel = "notes/retry.md"
    teammate(world, {rel: first, "notes/new.md": NOTE})
    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    c = load_context("team", None).corpora["team"]
    write(world.team / "staged.md", "unrelated staged draft\n")
    g(world.team, "add", "staged.md")
    head = g(world.team, "rev-parse", "HEAD")
    real_git = pull.git

    def refuse_ref(top, *args, **kw):
        if args[:1] == ("update-ref",) and "divan pull: fast-forward" in args:
            raise pull.ConfigError("simulated: branch ref is busy")
        return real_git(top, *args, **kw)

    with monkeypatch.context() as failure:
        failure.setattr(pull, "git", refuse_ref)
        assert pull.pull_corpus(c).status == "failed"
    assert (world.team / rel).read_text() == first
    assert g(world.team, "rev-parse", "HEAD") == head
    teammate(world, {rel: latest})
    r = pull.pull_corpus(c)
    assert r.status == "updated", r.message
    assert (world.team / rel).read_text() == latest
    assert g(world.team, "status", "--porcelain") == "A  staged.md\n"
    assert g(world.team, "show", ":staged.md") == "unrelated staged draft\n"
    assert not (world.team / ".git" / "divan-pull-recovery.json").exists()


def test_interrupted_pull_recovers_index_but_keeps_later_worktree_edit(world, monkeypatch):
    setup_repo(world, world.tmp)
    rel = "notes/retry.md"
    incoming = "teammate updated the existing note\n"
    teammate(world, {rel: incoming, "notes/new.md": NOTE})
    write(world.team / "staged.md", "unrelated staged draft\n")
    g(world.team, "add", "staged.md")
    gitdir = world.team / ".git"
    before = (gitdir / "index").read_bytes()
    _interrupt_pull(world)
    assert g(world.team, "show", f"HEAD:{rel}") == incoming
    assert (gitdir / "index").read_bytes() == before
    assert (world.team / rel).read_text() == incoming

    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    c = load_context("team", None).corpora["team"]
    assert "index.lock" in pull.pull_corpus(c).message
    assert (gitdir / "index.lock").exists()  # a live Git command could own it; never steal it
    (gitdir / "index.lock").unlink()
    write(world.team / rel, "my later unstaged draft\n")
    r = pull.pull_corpus(c)
    assert r.status == "current" and "repaired the index" in r.message, (r.status, r.message)
    assert g(world.team, "show", f":{rel}") == incoming
    assert (world.team / rel).read_text() == "my later unstaged draft\n"
    assert g(world.team, "show", ":staged.md") == "unrelated staged draft\n"
    assert g(world.team, "status", "--porcelain") == " M notes/retry.md\nA  staged.md\n"
    assert not (gitdir / "divan-pull-recovery.json").exists()


def test_interrupted_pull_does_not_guess_when_the_index_has_changed(world, monkeypatch):
    setup_repo(world, world.tmp)
    rel = "notes/retry.md"
    incoming = "teammate updated the existing note\n"
    teammate(world, {rel: incoming})
    _interrupt_pull(world)
    gitdir = world.team / ".git"
    (gitdir / "index.lock").unlink()
    write(world.team / rel, "my later staged draft\n")
    g(world.team, "add", rel)
    write(world.team / rel, incoming)
    before = (gitdir / "index").read_bytes()

    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    c = load_context("team", None).corpora["team"]
    r = pull.pull_corpus(c)
    assert r.status == "skipped" and rel in r.message and "git --literal-pathspecs reset" in r.message
    assert (gitdir / "index").read_bytes() == before
    assert g(world.team, "show", f":{rel}") == "my later staged draft\n"
    assert (world.team / rel).read_text() == incoming
    assert (gitdir / "divan-pull-recovery.json").exists()
    # After saving the draft, the owner can recover just this path and leave the worktree alone.
    g(world.team, "--literal-pathspecs", "reset", "-q", "HEAD", "--", rel)
    assert pull.pull_corpus(c).status == "current"
    assert (world.team / rel).read_text() == incoming
    assert not (gitdir / "divan-pull-recovery.json").exists()

def test_interrupted_pull_explains_stale_lock_before_ref_update(world, monkeypatch):
    setup_repo(world, world.tmp)
    rel = "notes/retry.md"
    incoming = "the teammate's update\n"
    teammate(world, {rel: incoming})
    head = g(world.team, "rev-parse", "HEAD")
    _interrupt_pull(world, before_ref=True)
    lock_path = world.team / ".git" / "index.lock"
    before = lock_path.read_bytes()
    assert g(world.team, "rev-parse", "HEAD") == head
    assert (world.team / rel).read_text() == incoming

    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    c = load_context("team", None).corpora["team"]
    r = pull.pull_corpus(c)
    assert r.status == "skipped"
    assert "an interrupted divan pull may have left index.lock" in r.message, r.message
    assert "only after confirming it is stale" in r.message
    assert lock_path.read_bytes() == before
    assert g(world.team, "rev-parse", "HEAD") == head


def test_an_index_lock_without_a_journal_is_left_alone(world):
    setup_repo(world, world.tmp)
    teammate(world, {"notes/retry.md": "incoming\n"})
    lock_path = world.team / ".git" / "index.lock"
    with lock_path.open("xb") as lockfile:
        lockfile.write(b"owned by another git command")
        lockfile.flush()
        _, reports = pull_team(world)
        assert reports[0]["status"] == "skipped"
        assert "index.lock exists" in reports[0]["message"]
        assert "interrupted divan pull" not in reports[0]["message"]
        assert lock_path.read_bytes() == b"owned by another git command"


def test_interrupted_pull_recovers_despite_unrelated_staging(world, monkeypatch):
    setup_repo(world, world.tmp)
    retry = "notes/retry.md"
    teammate(world, {retry: "incoming bytes\n", "notes/new.md": NOTE})
    _interrupt_pull(world)
    (world.team / ".git" / "index.lock").unlink()

    # One unrelated file is new, another is staged with an edit. Staging the
    # already-correct contents of an affected file is harmless as well.
    write(world.team / "unrelated.md", "new staged draft\n")
    write(world.team / "notes/other.md", "edited staged draft\n")
    g(world.team, "add", "unrelated.md", "notes/other.md", "notes/new.md")
    write(world.team / retry, "leave my unstaged draft alone\n")
    assert g(world.team, "show", f":{retry}") != "incoming bytes\n"

    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    c = load_context("team", None).corpora["team"]
    r = pull.pull_corpus(c)
    assert r.status == "current" and "repaired the index" in r.message, r.message
    assert g(world.team, "show", f":{retry}") == "incoming bytes\n"
    assert g(world.team, "show", ":unrelated.md") == "new staged draft\n"
    assert g(world.team, "show", ":notes/other.md") == "edited staged draft\n"
    assert g(world.team, "show", ":notes/new.md") == NOTE
    assert (world.team / retry).read_text() == "leave my unstaged draft alone\n"
    assert set(g(world.team, "status", "--porcelain").splitlines()) == {
        "M  notes/other.md", " M notes/retry.md", "A  unrelated.md",
    }
    assert not (world.team / ".git" / "divan-pull-recovery.json").exists()


def test_interrupted_pull_can_recover_a_previous_version_journal(world, monkeypatch):
    setup_repo(world, world.tmp)
    teammate(world, {"notes/retry.md": "incoming\n"})
    gitdir = world.team / ".git"
    old_head = g(world.team, "rev-parse", "HEAD").strip()
    old_hash = hashlib.sha256((gitdir / "index").read_bytes()).hexdigest()
    _interrupt_pull(world)
    (gitdir / "index.lock").unlink()
    tip = g(world.team, "rev-parse", "HEAD").strip()
    marker = gitdir / "divan-pull-recovery.json"
    marker.write_text(json.dumps({"branch": "main", "head": old_head, "tip": tip, "index_hash": old_hash}),
                      encoding="utf-8")

    monkeypatch.setenv("DIVAN_CONFIG", str(world.cfg))
    c = load_context("team", None).corpora["team"]
    result = pull.pull_corpus(c)
    assert result.status == "current" and "repaired the index" in result.message, result.message
    assert g(world.team, "status", "--porcelain") == ""
    assert not marker.exists()
