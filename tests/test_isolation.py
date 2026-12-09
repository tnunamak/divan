import builtins
import sqlite3

from conftest import CANARY, jq

from divan import cli


def test_team_profile_never_sees_canary(world):
    outs = []
    for args in (["find", "retry"], ["find", "retry", "--json"], ["find", CANARY],
                 ["find", "budget", "--all", "--json"], ["list", "--json"], ["corpora"], ["check"]):
        r = world.run(*args, "--profile", "team")
        outs.append(r.stdout + r.stderr)
    assert all(CANARY not in o for o in outs)
    # the private corpus is unreachable by name
    r = world.run("find", "retry", "--corpus", "private", "--profile", "team")
    assert r.returncode == 2 and CANARY not in r.stdout
    # index files: only the team index exists, and it holds no canary
    files = sorted(p.name for p in world.cache.glob("*.sqlite"))
    assert files and all(f.startswith("team-") for f in files) and len(files) == 1
    assert CANARY.encode() not in b"".join(p.read_bytes() for p in world.cache.iterdir())


def test_team_profile_opens_no_private_path(world, monkeypatch):
    # populate private index first via the default profile
    r = world.run("find", CANARY)
    assert CANARY in r.stdout
    opened = []
    real_open, real_connect = builtins.open, sqlite3.connect

    def spy_open(f, *a, **k):
        opened.append(str(f))
        return real_open(f, *a, **k)

    def spy_connect(f, *a, **k):
        opened.append(str(f))
        return real_connect(f, *a, **k)

    for k, v in world.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(sqlite3, "connect", spy_connect)
    assert cli.main(["find", "retry", "--profile", "team"]) == 0
    assert cli.main(["list", "--profile", "team"]) == 0
    assert not [o for o in opened if "private" in o]


def test_default_profile_groups_per_corpus(world):
    d = jq(world.run("find", "retry", "--json"))
    assert [c["corpus"] for c in d["corpora"]] == ["private", "team"]
    assert all(h["corpus"] == c["corpus"] for c in d["corpora"] for h in c["hits"])
    out = world.run("find", "retry").stdout
    assert out.index("== private") < out.index("private:") < out.index("== team") < out.index("team:")


def test_profile_env_and_flag(world):
    r = world.run("corpora", env_extra={"DIVAN_PROFILE": "team"})
    assert "profile: team" in r.stdout and "private" not in r.stdout
    r = world.run("corpora", "--profile", "default", env_extra={"DIVAN_PROFILE": "team"})
    assert "profile: default" in r.stdout


def test_profile_roots_auto_selects_by_cwd_and_keeps_confinement(world, tmp_path):
    import json
    work = tmp_path / "tp-funnel" / "src"
    other = tmp_path / "personal-app"
    work.mkdir(parents=True)
    other.mkdir(parents=True)
    pat = str(tmp_path / "tp-*")
    world.cfg.write_text(
        world.cfg.read_text()
        + f'\n[profiles.work]\ncorpora = ["team"]\nwrite = "team"\nroots = [{json.dumps(pat)}]\n'
    )
    r_work = world.run("corpora", cwd=work)
    assert r_work.returncode == 0, r_work.stderr
    assert "profile: work" in r_work.stdout and "private" not in r_work.stdout
    # private canary stays completely invisible when auto-selected into work
    r_find = world.run("find", CANARY, cwd=work)
    assert CANARY not in r_find.stdout
    # outside tp-*, falls back to default
    r_other = world.run("corpora", cwd=other)
    assert "profile: default" in r_other.stdout
    # explicit --profile still overrides cwd match
    r_explicit = world.run("corpora", "--profile", "default", cwd=work)
    assert "profile: default" in r_explicit.stdout


def test_profile_roots_star_stays_in_one_folder_name(world, tmp_path):
    import json
    deep = tmp_path / "tp" / "x-funnel"
    deep.mkdir(parents=True)
    pat = str(tmp_path / "*-funnel")  # must not match tp/x-funnel
    world.cfg.write_text(world.cfg.read_text()
                         + f'\n[profiles.work]\ncorpora = ["team"]\nroots = [{json.dumps(pat)}]\n')
    assert "profile: default" in world.run("corpora", cwd=deep).stdout
    world.cfg.write_text(world.cfg.read_text().replace(f"roots = [{json.dumps(pat)}]", "roots = 5"))
    r = world.run("corpora", cwd=deep)
    assert r.returncode != 0 and "roots must be a string or list of strings" in r.stderr


def test_profile_roots_relative_to_config_and_ties_refuse(world, tmp_path):
    repo = tmp_path / "work" / "repo"
    repo.mkdir(parents=True)
    rel = f"../{tmp_path.name}/work"  # relative to the config file, through `..`
    base = world.cfg.read_text()
    world.cfg.write_text(base + f'\n[profiles.work]\ncorpora = ["team"]\nroots = ["{rel}"]\n')
    assert "profile: work" in world.run("corpora", cwd=repo).stdout
    world.cfg.write_text(base + f'\n[profiles.work]\ncorpora = ["team"]\nroots = ["{rel}"]\n'
                         f'\n[profiles.work2]\ncorpora = ["team"]\nroots = ["{rel}"]\n')
    r = world.run("corpora", cwd=repo)
    assert r.returncode != 0 and "work, work2" in r.stderr and "private" not in r.stdout
    world.cfg.write_text(base + '\n[profiles.work]\ncorpora = ["team"]\nroots = 5\n')
    r = world.run("corpora", "--profile", "work", cwd=repo)
    assert r.returncode != 0 and "roots must be a string or list of strings" in r.stderr


def test_profile_roots_with_nul_do_not_match_or_crash(world, tmp_path):
    from divan.config import _match_profile
    here = tmp_path / "work" / "project"
    here.mkdir(parents=True)
    # A stray NUL in the literal prefix (before any glob) makes Path.resolve
    # raise ValueError; that root simply cannot match.
    for raw in (f"{tmp_path}/work\x00/project", f"{tmp_path}/work\x00/*", "work\x00/*"):
        assert _match_profile({"work": {"roots": [raw]}}, here, tmp_path) is None
    # A bad root does not hide a good one.
    profiles = {"bad": {"roots": ["bad\x00/*"]}, "work": {"roots": ["work/*"]}}
    assert _match_profile(profiles, here, tmp_path) == "work"
    # End to end: the config-file spelling (TOML \u0000) falls back to default.
    world.cfg.write_text(world.cfg.read_text()
                         + '\n[profiles.work]\ncorpora = ["team"]\nroots = ["work\\u0000/*"]\n')
    r = world.run("corpora", cwd=here)
    assert r.returncode == 0, r.stderr
    assert "profile: default" in r.stdout
