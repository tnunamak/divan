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
