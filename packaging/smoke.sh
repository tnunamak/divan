#!/bin/sh
# Smoke-test the built files in dist/: for the wheel and for the sdist, make a fresh venv, install
# that exact file (the package itself is never fetched from an index; its one dependency is),
# and run `divan --version`, `divan --help` and `divan skill`.
# usage: packaging/smoke.sh DIST_DIR EXPECTED_VERSION
set -eu

dist="${1:?usage: smoke.sh DIST_DIR EXPECTED_VERSION}"
want="${2:?usage: smoke.sh DIST_DIR EXPECTED_VERSION}"
work="$(mktemp -d "${TMPDIR:-/tmp}/divan-smoke.XXXXXX")"
trap 'rm -rf "$work"' EXIT

set -- "$dist"/*.whl; [ "$#" = 1 ] && [ -f "$1" ] || { echo "smoke: need exactly one wheel in $dist" >&2; exit 1; }
wheel="$1"
set -- "$dist"/*.tar.gz; [ "$#" = 1 ] && [ -f "$1" ] || { echo "smoke: need exactly one sdist in $dist" >&2; exit 1; }
sdist="$1"

check_install() {
  kind="$1"; file="$2"
  venv="$work/$kind"
  uv venv -q "$venv"
  uv pip install -q --python "$venv/bin/python" "pyyaml>=6"
  # --no-index: the file must install on its own; nothing is looked up for divan-cli itself
  # (an sdist still needs its build backend, hatchling, from the index: allow that one).
  if [ "$kind" = sdist ]; then
    uv pip install -q --python "$venv/bin/python" "hatchling>=1.27"
    uv pip install -q --python "$venv/bin/python" --no-deps --no-build-isolation "$file"
  else
    uv pip install -q --python "$venv/bin/python" --no-deps --no-index "$file"
  fi
  bin="$venv/bin/divan"
  got="$("$bin" --version)"
  [ "$got" = "divan $want" ] || { echo "smoke($kind): version '$got', expected 'divan $want'" >&2; exit 1; }
  "$bin" --help >/dev/null
  skill="$("$bin" skill)"
  case "$skill" in *"divan find"*) ;; *) echo "smoke($kind): 'divan skill' did not print the skill" >&2; exit 1 ;; esac
  # the hook code ships: a SessionStart call answers with the standing rule
  out="$(printf '{"session_id":"smoke"}' | XDG_STATE_HOME="$work/state" DIVAN_CONFIG="$work/none.toml" "$bin" hook claude SessionStart)"
  case "$out" in *"divan find"*) ;; *) echo "smoke($kind): the hook did not answer" >&2; exit 1 ;; esac
  echo "smoke($kind): ok ($got)"
}

# What each file must contain.
unzip -Z1 "$wheel" | grep -qx 'divan/SKILL.md' || { echo "smoke: wheel lacks divan/SKILL.md" >&2; exit 1; }
tar tzf "$sdist" > "$work/sdist.list"
for f in skills/divan/SKILL.md src/divan/SKILL.md hooks/claude.json hooks/codex.json hooks.json \
         .claude-plugin/plugin.json .codex-plugin/plugin.json .antigravity-plugin/plugin.json; do
  grep -Eq "^[^/]+/$f\$" "$work/sdist.list" || { echo "smoke: sdist lacks $f" >&2; exit 1; }
done

check_install wheel "$wheel"
check_install sdist "$sdist"
