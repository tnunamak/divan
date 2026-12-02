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
    job = wf["jobs"]["build-and-publish"]
    assert job["environment"]["name"] == "pypi"
    assert job["permissions"]["id-token"] == "write"
    assert "homebrew" in wf["jobs"]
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
    skill = zipfile.ZipFile(wheel).read("divan/SKILL.md").decode()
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


def test_installer_installs_then_upgrades(tmp_path):
    r, log = run_installer(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "uv tool install divan-cli" in log and not any("divan agent" in l for l in log)
    assert "export PATH=" in r.stdout and "agent setup" in r.stdout
    r, log = run_installer(tmp_path, uv_has_tool=True)
    assert "uv tool upgrade divan-cli" in log and "uv tool install divan-cli" not in log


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
