import builtins
import json
import os
import subprocess
import sys
import sqlite3

import pytest
from conftest import jq, write

from divan import cli, index as ix
from divan.config import load_context, ConfigError
from divan.land import land


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout


# ---- P1-1: a profile is confinement -------------------------------------------------

def test_path_and_profile_are_mutually_exclusive(world):
    r = world.run("find", "retry", "--path", str(world.team), "--profile", "team")
    assert r.returncode == 2 and "--path" in r.stderr
    r = world.run("find", "retry", "--path", str(world.team), env_extra={"DIVAN_PROFILE": "team"})
    assert r.returncode == 2 and "--path" in r.stderr


def test_excluded_roots_are_never_resolved_or_statted(world, monkeypatch):
    seen = []
    for mod, name in ((os.path, "realpath"), (os, "stat"), (os, "lstat"), (os.path, "exists"), (os.path, "isdir")):
        real = getattr(mod, name)

        def spy(p, *a, _real=real, **k):
            seen.append(str(p))
            return _real(p, *a, **k)
        monkeypatch.setattr(mod, name, spy)
    for k, v in world.env.items():
        monkeypatch.setenv(k, v)
    ctx = load_context("team", None)
    assert list(ctx.corpora) == ["team"]
    assert not [s for s in seen if str(world.priv) in s]


# ---- P1-2: paths cannot escape a corpus -------------------------------------------------

@pytest.fixture
def outside(world):
    out = world.tmp / "outside"
    write(out / "canary.md", "---\ntitle: zzoutsidecanary\n---\nzzoutsidecanary mail leak@corp.io\n")
    return out


def test_symlinks_leaving_the_root_are_not_indexed_or_checked(world, outside):
    os.symlink(outside / "canary.md", world.team / "notes" / "link.md")
    os.symlink(outside, world.team / "linkdir")
    r = world.run("find", "zzoutsidecanary", "--profile", "team")
    assert "zzoutsidecanary" not in r.stdout
    r = world.run("list", "--profile", "team", "--json")
    assert "link" not in r.stdout and "canary" not in r.stdout
    r = world.run("check", "--profile", "team")
    assert "leak@corp.io" not in r.stdout and "link" not in r.stdout


def test_template_and_new_output_cannot_escape(world, outside):
    write(world.team / "divan.toml",
          '[[collections]]\nname="f"\npath="notes/*.md"\ntemplate="../outside/canary.md"\n')
    r = world.run("new", "--title", "x", "--collection", "f", "--profile", "team")
    assert r.returncode == 2 and not (world.team / "notes" / "x.md").exists()
    os.symlink(outside, world.team / "notes" / "out")
    write(world.team / "divan.toml", "")
    r = world.run("new", "--title", "planted", "--dir", "notes/out", "--profile", "team")
    assert r.returncode == 2 and not (outside / "planted.md").exists()
    # a dangling symlink at the destination is not followed either
    os.symlink(outside / "victim.md", world.team / "victim.md")
    r = world.run("new", "--title", "victim", "--profile", "team")
    assert r.returncode == 2 and not (outside / "victim.md").exists()


def test_divan_toml_symlink_out_is_refused(world, outside):
    (world.team / "divan.toml").unlink()
    write(outside / "d.toml", "[corpus]\nshared = true\n")
    os.symlink(outside / "d.toml", world.team / "divan.toml")
    assert world.run("find", "retry", "--profile", "team").returncode == 2


# ---- P1-3: the cache cannot mix up corpora -----------------------------------------------

def test_same_name_different_roots_get_separate_caches(world, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    write(a / "x.md", "# A\nalphaonly\n")
    write(b / "y.md", "# B\nbetaonly\n")
    cfgs = []
    for n, root in (("a", a), ("b", b)):
        c = tmp_path / f"{n}.toml"
        c.write_text(f'[corpora.kb]\npath = {json.dumps(str(root))}\n')
        cfgs.append({"DIVAN_CONFIG": str(c)})
    assert "kb:x.md" in world.run("find", "alphaonly", env_extra=cfgs[0]).stdout
    assert "kb:y.md" in world.run("find", "betaonly", env_extra=cfgs[1]).stdout
    assert "kb:x.md" in world.run("find", "alphaonly", env_extra=cfgs[0]).stdout
    assert len(list(world.cache.glob("kb-*.sqlite"))) == 2
    for db in world.cache.glob("kb-*.sqlite"):
        con = sqlite3.connect(db)
        root = con.execute("SELECT v FROM kv WHERE k='root'").fetchone()[0]
        n = con.execute("SELECT count(*) FROM meta").fetchone()[0]
        assert n == 1 and root in (str(a), str(b))


def test_status_verifies_root(world):
    world.run("find", "retry", "--profile", "team")
    db = next(world.cache.glob("team-*.sqlite"))
    con = sqlite3.connect(db)
    con.execute("UPDATE kv SET v='/elsewhere' WHERE k='root'")
    con.commit()
    con.close()
    d = jq(world.run("corpora", "--json", "--profile", "team"))
    assert d["corpora"][0]["indexed"] == 0 and d["corpora"][0]["updated"] is None


def test_cache_dir_inside_a_corpus_is_refused(world):
    r = world.run("find", "retry", "--profile", "team", env_extra={"DIVAN_CACHE": str(world.team / ".cache")})
    assert r.returncode == 2 and "cache" in r.stderr


def test_query_runs_while_the_lock_is_held(world):
    ctx = load_context("team", None, env=world.env)
    c = ctx.corpora["team"]
    with ix.session(ctx, c) as db:
        p = subprocess.Popen([sys.executable, "-m", "divan", "find", "retry", "--profile", "team"],
                             env=world.env, stdout=subprocess.PIPE, text=True)
        with pytest.raises(subprocess.TimeoutExpired):
            p.wait(timeout=1.5)
        assert db.execute("SELECT count(*) FROM meta").fetchone()[0] >= 2
    assert "team:notes/retry.md" in p.communicate(timeout=30)[0]


# ---- P1-4: land commits exactly the given files ------------------------------------------

def repo_with_remote(world):
    bare = world.tmp / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    git(world.team, "init", "-q", "-b", "main")
    git(world.team, "add", "-A")
    git(world.team, "-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-qm", "init")
    git(world.team, "remote", "add", "origin", str(bare))
    git(world.team, "push", "-q", "-u", "origin", "main")
    return bare


GOOD = "---\ntitle: G\nstatus: draft\n---\nbody\n"


def test_land_rejects_globs_directories_and_missing(world):
    repo_with_remote(world)
    write(world.team / "notes" / "g.md", GOOD)
    for arg in ("notes/*.md", "notes", "notes/missing.md"):
        r = world.run("land", str(world.team / arg), "-m", "x", "--profile", "team")
        assert r.returncode == 2, arg
    assert git(world.team, "log", "--format=%s").split("\n")[0] == "init"


def test_land_uses_literal_pathspecs(world):
    bare = repo_with_remote(world)
    write(world.team / "notes" / "a.md", GOOD)
    write(world.team / "notes" / "[ab].md", GOOD)
    r = world.run("land", str(world.team / "notes" / "[ab].md"), "-m", "lit", "--profile", "team")
    assert r.returncode == 0, r.stderr
    assert git(bare, "show", "--name-only", "--format=", "main").split("\n")[0] == "notes/[ab].md"
    assert "notes/a.md" not in git(bare, "ls-tree", "-r", "--name-only", "main")


def commit(repo, msg):
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-qm", msg)


def test_land_publishes_only_its_own_commit_not_other_local_ones(world):
    bare = repo_with_remote(world)
    write(world.team / "notes" / "secretish.md", GOOD)
    commit(world.team, "local only")
    write(world.team / "notes" / "g.md", GOOD)
    r = world.run("land", str(world.team / "notes" / "g.md"), "-m", "g", "--profile", "team")
    assert r.returncode == 0, r.stderr
    assert git(bare, "log", "--format=%s", "main").split() == ["g", "init"]
    assert "divan pull" in r.stderr
    assert git(world.team, "log", "--format=%s", "-1") == "local only\n"  # local branch untouched


def test_commit_already_on_a_second_remote_is_not_pushed_to_origin(world):
    bare = repo_with_remote(world)
    second = world.tmp / "second.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(second)], check=True)
    git(world.team, "remote", "add", "second", str(second))
    write(world.team / "notes" / "onsecond.md", GOOD)
    commit(world.team, "only for second")
    git(world.team, "push", "-q", "second", "main")
    write(world.team / "notes" / "g.md", GOOD)
    r = world.run("land", str(world.team / "notes" / "g.md"), "-m", "g", "--profile", "team")
    assert r.returncode == 0, r.stderr
    assert git(bare, "log", "--format=%s", "main").split() == ["g", "init"]
    assert "onsecond.md" not in git(bare, "ls-tree", "-r", "--name-only", "main")


def test_push_is_bound_to_the_candidate_not_head(world, monkeypatch):
    import divan.land as L
    bare = repo_with_remote(world)
    write(world.team / "notes" / "g.md", GOOD)

    def other_agent_commits(top, cand):
        write(world.team / "notes" / "late.md", GOOD)
        commit(world.team, "late local commit")
    monkeypatch.setattr(L, "_before_push", other_agent_commits)
    for k, v in world.env.items():
        monkeypatch.setenv(k, v)
    land(load_context("team", None), [str(world.team / "notes" / "g.md")], "g", log=lambda s: None)
    assert git(bare, "log", "--format=%s", "main").split() == ["g", "init"]
    assert git(world.team, "log", "--format=%s", "-1") == "late local commit\n"


def test_destination_moving_rebuilds_on_the_new_tip(world, monkeypatch):
    import divan.land as L
    bare = repo_with_remote(world)
    other = world.tmp / "other2"
    subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True)
    write(world.team / "notes" / "g.md", GOOD)
    calls = []

    def move(top, cand):
        if not calls:  # first attempt only: someone pushes to the destination first
            write(other / "theirs.md", "t\n")
            commit(other, "theirs")
            git(other, "push", "-q")
        calls.append(cand)
    monkeypatch.setattr(L, "_before_push", move)
    for k, v in world.env.items():
        monkeypatch.setenv(k, v)
    land(load_context("team", None), [str(world.team / "notes" / "g.md")], "g", log=lambda s: None)
    assert len(calls) == 2
    assert git(bare, "log", "--format=%s", "main").split() == ["g", "theirs", "init"]


def test_land_commits_the_bytes_check_inspected(world, monkeypatch):
    bare = repo_with_remote(world)
    f = world.team / "notes" / "race.md"
    write(f, GOOD)
    import divan.land as L
    real = L.check_corpus

    def racing(*a, **k):
        out = real(*a, **k)
        f.write_text(GOOD + "now with /home/alice/key and bob@corp.io\n")  # edited after the check
        return out
    monkeypatch.setattr(L, "check_corpus", racing)
    for k, v in world.env.items():
        monkeypatch.setenv(k, v)
    ctx = load_context("team", None)
    land(ctx, [str(f)], "race", log=lambda s: None)
    assert git(bare, "show", "main:notes/race.md") == GOOD


# ---- P2: path arguments must stay inside the corpus --------------------------------------

def test_check_rejects_paths_outside_the_corpus(world, outside):
    r = world.run("check", str(outside / "canary.md"), "--profile", "team")
    assert r.returncode == 2 and "leak@corp.io" not in r.stdout
    r = world.run("check", "../outside/canary.md", "--profile", "team", cwd=world.team / "notes")
    assert r.returncode == 2
    os.symlink(outside / "canary.md", world.team / "notes" / "ln.md")
    r = world.run("check", "notes/ln.md", "--profile", "team")
    assert r.returncode == 2
    r = world.run("check", "notes/does-not-exist.md", "--profile", "team")
    assert r.returncode == 2


def test_check_expands_directories_and_files(world):
    write(world.team / "deep" / "er" / "bad.md", "---\ntitle: [unclosed\n---\n")
    write(world.team / "deep" / "ok.md", "# fine\n")
    for arg in ("deep", "deep/", str(world.team / "deep")):
        d = jq(world.run("check", arg, "--profile", "team", "--json", "--explain"))
        assert {e["path"] for e in d["explain"]} == {"deep/er/bad.md", "deep/ok.md"}, arg
        assert [f["path"] for f in d["findings"] if f["rule"] == "frontmatter"] == ["deep/er/bad.md"]
    d = jq(world.run("check", "deep/er/bad.md", "--profile", "team", "--json", "--explain"))
    assert [e["path"] for e in d["explain"]] == ["deep/er/bad.md"] and d["errors"] == 1
    os.symlink("deep", world.team / "linked")
    d = jq(world.run("check", "linked", "--profile", "team", "--json", "--explain"))
    assert len(d["explain"]) == 2


# ---- third review: lost updates, untouched worktree, one destination ----------------------

def clone(world, bare, name):
    d = world.tmp / name
    subprocess.run(["git", "clone", "-q", str(bare), str(d)], check=True)
    return d


def test_second_land_on_the_same_note_conflicts_and_keeps_the_first_edit(world, tmp_path):
    bare = repo_with_remote(world)
    a, b = clone(world, bare, "ca"), clone(world, bare, "cb")
    cfg = tmp_path / "two.toml"
    cfg.write_text(f'[corpora.ra]\npath = {json.dumps(str(a))}\n[corpora.rb]\npath = {json.dumps(str(b))}\n'
                   '[profiles.pa]\ncorpora = ["ra"]\n[profiles.pb]\ncorpora = ["rb"]\n')
    env = {"DIVAN_CONFIG": str(cfg)}
    note = "notes/retry.md"
    (a / note).write_text("---\ntitle: A edit\nstatus: draft\n---\nA's change\n")
    (b / note).write_text("---\ntitle: B edit\nstatus: draft\n---\nB's change\n")
    ra = world.run("land", str(a / note), "-m", "a", "--profile", "pa", env_extra=env)
    assert ra.returncode == 0, ra.stderr
    rb = world.run("land", str(b / note), "-m", "b", "--profile", "pb", env_extra=env)
    assert rb.returncode == 2 and "conflict" in rb.stderr and note in rb.stderr
    assert "A's change" in git(bare, "show", f"main:{note}")
    assert git(bare, "log", "--format=%s", "main").split() == ["a", "init"]


def test_landing_the_same_bytes_someone_already_landed_is_not_a_conflict(world, tmp_path):
    bare = repo_with_remote(world)
    a, b = clone(world, bare, "ca"), clone(world, bare, "cb")
    cfg = tmp_path / "two.toml"
    cfg.write_text(f'[corpora.ra]\npath = {json.dumps(str(a))}\n[corpora.rb]\npath = {json.dumps(str(b))}\n'
                   '[profiles.pa]\ncorpora = ["ra"]\n[profiles.pb]\ncorpora = ["rb"]\n')
    env = {"DIVAN_CONFIG": str(cfg)}
    for d, p in ((a, "pa"), (b, "pb")):
        (d / "notes" / "retry.md").write_text("---\ntitle: Same\nstatus: draft\n---\nsame\n")
        assert world.run("land", str(d / "notes" / "retry.md"), "-m", p, "--profile", p, env_extra=env).returncode == 0


def test_land_leaves_local_files_untouched_and_reports_the_sha(world):
    bare = repo_with_remote(world)
    other = clone(world, bare, "other3")
    write(other / "theirs.md", "t\n")
    commit(other, "theirs")
    git(other, "push", "-q")
    write(world.team / "notes" / "g.md", GOOD)
    write(world.team / "notes" / "dirty.md", "unsaved edit\n")
    before = {p: p.read_bytes() for p in world.team.rglob("*") if p.is_file() and ".git" not in p.parts}
    head = git(world.team, "rev-parse", "HEAD")
    r = world.run("land", str(world.team / "notes" / "g.md"), "-m", "g", "--profile", "team")
    assert r.returncode == 0, r.stderr
    after = {p: p.read_bytes() for p in world.team.rglob("*") if p.is_file() and ".git" not in p.parts}
    assert after == before and git(world.team, "rev-parse", "HEAD") == head
    assert git(bare, "rev-parse", "main").strip() in r.stderr and "divan pull" in r.stderr


def test_land_refuses_when_push_url_differs_from_fetch_url(world):
    bare = repo_with_remote(world)
    mirror = world.tmp / "mirror.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(bare), str(mirror)], check=True)
    git(world.team, "config", "remote.origin.pushurl", str(mirror))
    write(world.team / "notes" / "g.md", GOOD)
    r = world.run("land", str(world.team / "notes" / "g.md"), "-m", "g", "--profile", "team")
    assert r.returncode == 2 and "one destination" in r.stderr
    assert git(bare, "log", "--format=%s", "main").split() == ["init"]
    assert git(mirror, "log", "--format=%s", "main").split() == ["init"]
    # pushInsteadOf is applied too
    git(world.team, "config", "--unset", "remote.origin.pushurl")
    git(world.team, "config", f"url.{mirror}.pushInsteadOf", str(bare))
    r = world.run("land", str(world.team / "notes" / "g.md"), "-m", "g", "--profile", "team")
    assert r.returncode == 2 and "one destination" in r.stderr


# ---- fourth review: one receiver, and the receiver's tip is checked at send time ----------

def test_land_refuses_a_second_push_url_without_printing_urls(world):
    bare = repo_with_remote(world)
    mirror = world.tmp / "mirror2.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(bare), str(mirror)], check=True)
    git(world.team, "config", "--add", "remote.origin.pushurl", str(bare))
    git(world.team, "config", "--add", "remote.origin.pushurl", str(mirror))
    write(world.team / "notes" / "g.md", GOOD)
    r = world.run("land", str(world.team / "notes" / "g.md"), "-m", "g", "--profile", "team")
    assert r.returncode == 2 and "more than one push URL" in r.stderr and "'origin'" in r.stderr
    assert str(mirror) not in r.stderr and str(bare) not in r.stderr
    assert git(bare, "log", "--format=%s", "main").split() == ["init"]
    assert git(mirror, "log", "--format=%s", "main").split() == ["init"]


def test_rewound_destination_is_not_republished(world, monkeypatch):
    import divan.land as L
    bare = repo_with_remote(world)
    init = git(bare, "rev-parse", "main").strip()
    other = clone(world, bare, "other4")
    write(other / "middle.md", "m\n")
    commit(other, "middle")
    git(other, "push", "-q")
    middle = git(bare, "rev-parse", "main").strip()
    write(world.team / "notes" / "g.md", GOOD)
    calls = []

    def rewind(top, cand):
        if not calls:  # first attempt: the destination is rewound to an ancestor before the push
            git(bare, "update-ref", "refs/heads/main", init)
        calls.append(cand)
    monkeypatch.setattr(L, "_before_push", rewind)
    for k, v in world.env.items():
        monkeypatch.setenv(k, v)
    try:
        land(load_context("team", None), [str(world.team / "notes" / "g.md")], "g", log=lambda s: None)
    except ConfigError:
        pass  # refusing is also acceptable; republishing is not
    r = subprocess.run(["git", "-C", str(bare), "merge-base", "--is-ancestor", middle, "main"])
    assert r.returncode != 0, "the rewound commit was published again"
    assert len(calls) == 2 and git(bare, "log", "--format=%s", "main").split() == ["g", "init"]


# ---- fifth review: the push changes one ref only, and a chmod upstream is a change ---------

def test_land_pushes_no_tags_even_with_follow_tags(world):
    bare = repo_with_remote(world)
    git(world.team, "config", "push.followTags", "true")
    git(world.team, "-c", "user.name=t", "-c", "user.email=t@e.x", "tag", "-a", "v-private", "-m", "t")
    write(world.team / "notes" / "g.md", GOOD)
    r = world.run("land", str(world.team / "notes" / "g.md"), "-m", "g", "--profile", "team")
    assert r.returncode == 0, r.stderr
    assert git(bare, "for-each-ref", "--format=%(refname)") == "refs/heads/main\n"


def test_mode_only_change_upstream_is_a_conflict(world):
    bare = repo_with_remote(world)
    other = clone(world, bare, "other5")
    git(other, "update-index", "--chmod=+x", "notes/retry.md")
    git(other, "-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-qm", "chmod")
    git(other, "push", "-q")
    write(world.team / "notes" / "retry.md", "---\ntitle: Team retry guide\nstatus: draft\n---\nedited\n")
    r = world.run("land", str(world.team / "notes" / "retry.md"), "-m", "edit", "--profile", "team")
    assert r.returncode == 2 and "conflict" in r.stderr
    assert git(bare, "log", "--format=%s", "main").split() == ["chmod", "init"]


def test_one_push_url_with_a_space_in_its_path_is_accepted(world):
    bare = world.tmp / "my remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    git(world.team, "init", "-q", "-b", "main")
    commit(world.team, "init")
    git(world.team, "remote", "add", "origin", str(bare))
    git(world.team, "push", "-q", "-u", "origin", "main")
    write(world.team / "notes" / "g.md", GOOD)
    r = world.run("land", str(world.team / "notes" / "g.md"), "-m", "g", "--profile", "team")
    assert r.returncode == 0, r.stderr
    assert git(bare, "log", "--format=%s", "main").split() == ["g", "init"]


def test_land_uses_the_validated_url_even_if_the_remote_is_rewritten_mid_run(world, monkeypatch):
    import divan.land as L
    bare = repo_with_remote(world)
    decoy = world.tmp / "decoy.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(bare), str(decoy)], check=True)
    write(world.team / "notes" / "g.md", GOOD)
    calls = []

    def rewrite_remote(top, cand):
        git(top, "remote", "set-url", "origin", str(decoy))   # after validation, before the push
        if not calls:       # first attempt only: also force a retry so a second push happens
            other = world.tmp / "other3"
            subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True)
            write(other / "theirs.md", "t\n")
            commit(other, "theirs")
            git(other, "push", "-q")
        calls.append(cand)
    monkeypatch.setattr(L, "_before_push", rewrite_remote)
    for k, v in world.env.items():
        monkeypatch.setenv(k, v)
    land(load_context("team", None), [str(world.team / "notes" / "g.md")], "g", log=lambda s: None)
    assert len(calls) == 2                                           # the retry ran, and used the same URL
    assert git(bare, "log", "--format=%s", "main").split() == ["g", "theirs", "init"]
    assert git(decoy, "log", "--format=%s", "main").split() == ["init"]   # the decoy never received it
