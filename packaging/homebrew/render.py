#!/usr/bin/env python3
"""Render divan.rb.tmpl from PyPI JSON metadata for divan-cli and pyyaml.

usage: render.py DIVAN_JSON PYYAML_JSON [VERSION] > divan.rb
Each JSON file is the output of https://pypi.org/pypi/<name>/json (or .../<version>/json).
"""
import json
import sys
from pathlib import Path


def sdist(meta: dict, version: str | None = None) -> tuple[str, str]:
    version = version or meta["info"]["version"]
    files = meta["urls"] if meta["info"]["version"] == version else meta["releases"][version]
    for f in files:
        if f["packagetype"] == "sdist":
            return f["url"], f["digests"]["sha256"]
    raise SystemExit(f"no sdist for {meta['info']['name']} {version}")


def render(divan: dict, pyyaml: dict, version: str | None = None) -> str:
    tmpl = (Path(__file__).parent / "divan.rb.tmpl").read_text()
    d_url, d_sha = sdist(divan, version)
    y_url, y_sha = sdist(pyyaml)
    for k, v in {"@SDIST_URL@": d_url, "@SDIST_SHA256@": d_sha,
                 "@PYYAML_URL@": y_url, "@PYYAML_SHA256@": y_sha}.items():
        tmpl = tmpl.replace(k, v)
    return tmpl


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) < 2:
        raise SystemExit(__doc__)
    sys.stdout.write(render(json.loads(Path(a[0]).read_text()), json.loads(Path(a[1]).read_text()),
                            a[2] if len(a) > 2 else None))
