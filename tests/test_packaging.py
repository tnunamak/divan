import os
import shutil
import stat
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "packaging" / "homebrew"))
import render  # noqa: E402


def test_name_and_versions_agree():
    py = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert py["name"] == "divan-cli"
    assert tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]["divan"]
    from divan import __version__
    assert py["version"] == __version__


def test_release_publishes_only_from_a_published_github_release():
    import yaml
    wf = yaml.safe_load((ROOT / ".github/workflows/package.yml").read_text())
    on = wf.get("on", wf.get(True))  # PyYAML reads a bare `on:` key as True
    assert on == {"release": {"types": ["published"]}}
    assert "tag" in (ROOT / ".github/workflows/package.yml").read_text().split("pytest")[0]


def test_workflow_matches_the_pypi_publisher():
    import yaml
    wf = yaml.safe_load((ROOT / ".github/workflows/package.yml").read_text())
    job = wf["jobs"]["publish"]
    assert job["environment"]["name"] == "pypi"
    assert job["permissions"]["id-token"] == "write"
    assert "push-tap" in wf["jobs"]
    text = (ROOT / ".github/workflows/package.yml").read_text()
    assert "HOMEBREW_TAP_DEPLOY_KEY" in text and "git@github.com:tnunamak/homebrew-divan.git" in text


@pytest.mark.skipif(not shutil.which("uv"), reason="uv not installed")
def test_wheel_ships_the_skill_and_only_the_package(tmp_path):
    r = subprocess.run(["uv", "build", "--wheel", "-o", str(tmp_path)], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    wheel = next(tmp_path.glob("divan_cli-*.whl"))
    names = zipfile.ZipFile(wheel).namelist()
    assert "divan/SKILL.md" in names
    assert all(n.startswith(("divan/", "divan_cli-")) for n in names), names
    for mod in ("cli", "hooks", "agent", "settings", "join", "tomledit"):
        assert f"divan/{mod}.py" in names
    skill = zipfile.ZipFile(wheel).read("divan/SKILL.md").decode().replace("\r\n", "\n")
    assert skill == (ROOT / "skills/divan/SKILL.md").read_text()


def meta(name, version, url, sha):
    return {"info": {"name": name, "version": version},
            "urls": [{"packagetype": "bdist_wheel", "url": "w", "digests": {"sha256": "x"}},
                     {"packagetype": "sdist", "url": url, "digests": {"sha256": sha}}], "releases": {}}


def test_formula_rendering():
    out = render.render(meta("divan-cli", "0.2.0", "https://files/divan-cli-0.2.0.tar.gz", "a" * 64),
                        meta("PyYAML", "6.0.4", "https://files/pyyaml-6.0.4.tar.gz", "b" * 64), "0.2.0")
    assert 'url "https://files/divan-cli-0.2.0.tar.gz"' in out and "a" * 64 in out
    assert 'resource "pyyaml"' in out and "b" * 64 in out
    assert 'depends_on "python@3.13"' in out and "virtualenv_install_with_resources" in out
    assert "@" not in out.replace('"python@3.13"', "")  # no unreplaced placeholders


def test_formula_rendering_older_release_and_missing_sdist():
    m = meta("divan-cli", "0.3.0", "u3", "c" * 64)
    m["releases"] = {"0.2.0": [{"packagetype": "sdist", "url": "u2", "digests": {"sha256": "d" * 64}}]}
    assert render.sdist(m, "0.2.0") == ("u2", "d" * 64)
    with pytest.raises(SystemExit):
        render.sdist({"info": {"name": "x", "version": "1"}, "urls": [], "releases": {}}, "1")


# ---- install.sh ------------------------------------------------------------

def run_installer(tmp_path, *args, uv_has_tool=False):
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    uv = bin_ / "uv"
    uv.write_text(f"""#!/bin/sh
echo "uv $*" >> "{tmp_path}/log"
if [ "$1 $2" = "tool list" ]; then {'echo "divan-cli v0.1.0"' if uv_has_tool else 'true'}; fi
if [ "$1 $2 $3" = "tool dir --bin" ]; then echo "{bin_}"; fi
""")
    uv.chmod(uv.stat().st_mode | stat.S_IEXEC)
    div = bin_ / "divan"
    div.write_text(f'#!/bin/sh\necho "divan $*" >> "{tmp_path}/log"\n')
    div.chmod(div.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "log").write_text("")
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(tmp_path), "XDG_BIN_HOME": str(bin_)}
    sh = shutil.which("dash") or "sh"
    return subprocess.run([sh, str(ROOT / "install.sh"), *args], env=env, capture_output=True, text=True), \
        (tmp_path / "log").read_text().splitlines()


@pytest.mark.skipif(os.name == "nt", reason="install.sh is POSIX-only")
def test_installer_installs_then_upgrades(tmp_path):
    r, log = run_installer(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "uv tool install divan-cli" in log and not any("divan agent" in l for l in log)
    assert "export PATH=" in r.stdout and "agent setup" in r.stdout
    r, log = run_installer(tmp_path, uv_has_tool=True)
    assert "uv tool upgrade divan-cli" in log and "uv tool install divan-cli" not in log


@pytest.mark.skipif(os.name == "nt", reason="install.sh is POSIX-only")
def test_installer_agents_flag_and_dry_run_and_bad_flag(tmp_path):
    r, log = run_installer(tmp_path, "--agents")
    assert "divan agent setup -y" in log
    r, log = run_installer(tmp_path, "--dry-run", "--agents")
    assert r.returncode == 0 and "[dry-run]" in r.stdout and not any(l.startswith("divan") for l in log)
    assert not any("tool install" in l for l in log)
    r, _ = run_installer(tmp_path, "--wat")
    assert r.returncode == 2


def test_installer_never_touches_rc_files_and_is_posix(tmp_path):
    text = (ROOT / "install.sh").read_text()
    assert text.startswith("#!/bin/sh") and "UV_NO_MODIFY_PATH=1" in text
    assert ".bashrc" not in text and ".zshrc" not in text
    if shutil.which("shellcheck"):
        assert subprocess.run(["shellcheck", str(ROOT / "install.sh")]).returncode == 0


def _wf():
    import yaml
    return yaml.safe_load((ROOT / ".github/workflows/package.yml").read_text())


def _steps(job):
    return _wf()["jobs"][job]["steps"]


def test_workflow_never_interpolates_event_data_into_shell():
    for name, job in _wf()["jobs"].items():
        for st in job["steps"]:
            assert "${{" not in st.get("run", ""), f"{name}: {st.get('name')}"


def test_tests_and_build_share_one_checkout_and_publish_has_none():
    steps = _steps("test")
    runs = [st.get("run", "") for st in steps]
    uses = [st.get("uses", "") for st in steps]
    i_test = next(i for i, r in enumerate(runs) if "pytest" in r)
    i_build = next(i for i, r in enumerate(runs) if "uv build" in r)
    assert i_test < i_build
    i_smoke = next(i for i, r in enumerate(runs) if "packaging/smoke.sh" in r)
    i_digest = next(i for i, r in enumerate(runs) if "sha256sum" in r)
    assert i_build < i_smoke < i_digest          # smoke-test the built files before their digests are taken
    assert any(u.startswith("actions/upload-artifact") for u in uses)
    assert "git rev-parse HEAD" in "".join(runs)
    out = _wf()["jobs"]["test"]["outputs"]
    assert {"sha", "sdist_sha256", "wheel_sha256", "version"} <= set(out)
    pub = _wf()["jobs"]["publish"]["steps"]
    assert not any(st.get("uses", "").startswith("actions/checkout") for st in pub)
    text = "".join(st.get("run", "") for st in pub)
    assert "sha256sum -c" in text and "ls-remote" in text and "TESTED_SHA" in text
    assert any(st.get("uses", "").startswith("actions/download-artifact") for st in pub)
    assert any(st.get("uses", "").startswith("pypa/gh-action-pypi-publish") for st in pub)


def test_tag_is_validated_strictly():
    text = (ROOT / ".github/workflows/package.yml").read_text()
    assert "^v[0-9]+\\.[0-9]+\\.[0-9]+$" in text


def test_the_job_with_the_tap_key_runs_no_repo_code():
    jobs = _wf()["jobs"]
    holders = [n for n, j in jobs.items() if "HOMEBREW_TAP_DEPLOY_KEY" in str(j)]
    assert holders == ["push-tap"]
    job = jobs["push-tap"]
    assert set(job["needs"]) == {"test", "render-formula"}
    for st in job["steps"]:
        u = st.get("uses", "")
        assert not u.startswith("actions/checkout"), "the key job must not check out this repository"
        assert not u.startswith("astral-sh/"), "no uv in the key job"
        run = st.get("run", "")
        for bad in ("packaging/", "python", "uv ", "src/", "tests/", "./"):
            assert bad not in run, f"{bad!r} in a key-job step"
    assert any(st.get("uses", "").startswith("actions/download-artifact") for st in job["steps"])
    # the render job has repo code and no secrets at all
    render_job = jobs["render-formula"]
    assert "secrets." not in str(render_job)
    assert any(st.get("uses", "").startswith("actions/checkout") for st in render_job["steps"])
    assert "ref" in next(st for st in render_job["steps"] if st.get("uses", "").startswith("actions/checkout"))["with"]
    assert any(st.get("uses", "").startswith("actions/upload-artifact") for st in render_job["steps"])


def test_formula_refuses_a_sdist_that_is_not_the_tested_one():
    d = meta("divan-cli", "0.2.0", "https://files/d.tar.gz", "a" * 64)
    y = meta("PyYAML", "6.0.4", "https://files/y.tar.gz", "b" * 64)
    assert "a" * 64 in render.render(d, y, "0.2.0", "a" * 64)
    with pytest.raises(SystemExit):
        render.render(d, y, "0.2.0", "c" * 64)


def _fake_bin(tmp_path, curl_body=""):
    bin_ = tmp_path / "fb"
    bin_.mkdir(exist_ok=True)
    log = tmp_path / "calls"
    log.write_text("")
    for name in ("uv", "curl", "wget", "divan", "sh2"):
        f = bin_ / name
        body = curl_body if name == "curl" else ""
        f.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n{body}\n')
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return bin_, log


@pytest.mark.skipif(os.name == "nt", reason="install.sh is POSIX-only")
def test_truncated_installer_runs_nothing(tmp_path):
    text = (ROOT / "install.sh").read_text()
    cuts = sorted({int(len(text) * f / 40) for f in range(1, 40)} | set(range(max(1, len(text) - 200), len(text))))
    bin_, log = _fake_bin(tmp_path)
    full_env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(tmp_path), "XDG_BIN_HOME": str(bin_)}
    subprocess.run(["sh", str(ROOT / "install.sh")], env=full_env, capture_output=True, text=True)
    assert "uv tool" in log.read_text(), "harness check: the complete script must call the fake uv"
    log.write_text("")
    for n in cuts:
        part = tmp_path / "part.sh"
        part.write_text(text[:n])
        env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(tmp_path), "XDG_BIN_HOME": str(bin_)}
        subprocess.run(["sh", str(part)], env=env, capture_output=True, text=True)
        assert log.read_text() == "", f"cut at {n} ran something: {log.read_text()}"


@pytest.mark.skipif(os.name == "nt", reason="install.sh is POSIX-only")
def test_installer_stops_when_the_uv_download_fails(tmp_path):
    bin_ = tmp_path / "nb"
    bin_.mkdir()
    log = tmp_path / "calls2"
    log.write_text("")
    curl = bin_ / "curl"
    curl.write_text(f'#!/bin/sh\necho "curl $*" >> "{log}"\nexit 22\n')
    curl.chmod(curl.stat().st_mode | stat.S_IEXEC)
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(tmp_path), "XDG_BIN_HOME": str(tmp_path / "nobin")}
    r = subprocess.run(["sh", str(ROOT / "install.sh")], env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "could not download" in r.stderr
    assert log.read_text().count("curl") == 1


def test_installer_has_no_pipe_to_sh_and_runs_main_last():
    text = (ROOT / "install.sh").read_text()
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    assert "| sh" not in code and "|sh" not in code
    assert text.endswith("\n}") and "\n{\nset -eu" in text  # one group, closing brace is the last byte
    assert "trap cleanup EXIT" in text and "mktemp" in text


def test_cli_reports_its_version():
    from divan import __version__
    r = subprocess.run([sys.executable, "-m", "divan", "--version"], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == f"divan {__version__}"


@pytest.mark.skipif(os.name == "nt" or not shutil.which("uv"), reason="smoke.sh requires POSIX sh and uv")
def test_smoke_script_passes_on_a_real_build_and_catches_a_wrong_version(tmp_path):
    from divan import __version__
    out = tmp_path / "dist"
    subprocess.run(["uv", "build", "-q", "--out-dir", str(out)], cwd=ROOT, check=True, capture_output=True)
    ok = subprocess.run(["sh", str(ROOT / "packaging" / "smoke.sh"), str(out), __version__],
                        capture_output=True, text=True)
    assert ok.returncode == 0, ok.stderr
    assert "smoke(wheel): ok" in ok.stdout and "smoke(sdist): ok" in ok.stdout
    bad = subprocess.run(["sh", str(ROOT / "packaging" / "smoke.sh"), str(out), "9.9.9"], capture_output=True, text=True)
    assert bad.returncode != 0 and "expected 'divan 9.9.9'" in bad.stderr


@pytest.mark.skipif(os.name != "nt" or not shutil.which("powershell"), reason="Windows PowerShell installer test")
def test_windows_installer_dry_run_and_help():
    ps = str(ROOT / "install.ps1")
    h = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps, "-Help"],
                       capture_output=True, text=True)
    assert h.returncode == 0 and "Usage: install.ps1" in h.stdout
    d = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps, "-DryRun", "-Agents"],
                       capture_output=True, text=True)
    assert d.returncode == 0 and "uv tool install divan-cli" in d.stdout and "agent setup -y" in d.stdout
