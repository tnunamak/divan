"""Markdown documents: frontmatter, title, tags."""
import json
import os
import re
import tomllib
from dataclasses import dataclass, field

import yaml


class _Loader(yaml.SafeLoader):
    """YAML 1.2-style booleans: only true/false, so `no` and `on` stay strings."""


_Loader.yaml_implicit_resolvers = {
    k: [(t, r) for t, r in v if t != "tag:yaml.org,2002:bool"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)

_FM = re.compile(r"\A---[ \t]*\r?\n(.*?)^---[ \t]*\r?$", re.S | re.M)
_TOML_FM_OPEN = re.compile(r"\A\+\+\+[ \t]*\r?\n")
_TOML_FM_CLOSE = re.compile(r"^\+\+\+[ \t]*\r?$", re.M)


@dataclass
class Doc:
    title: str
    tags: str
    fm: dict
    body: str
    has_frontmatter: bool = False
    error: str | None = None
    fm_end_line: int = 0
    extra: dict = field(default_factory=dict)


def _lenient(raw: str) -> dict:
    fm = {}
    for line in raw.splitlines():
        m = re.match(r"([A-Za-z_][\w-]*):\s*(.*)$", line)
        if m:
            fm[m.group(1)] = m.group(2).strip().strip("\"'")
    return fm


def _lenient_toml(raw: str) -> dict:
    """The top-level assignments that parse on their own, from TOML frontmatter that does not."""
    fm = {}
    for line in raw.splitlines():
        if line.lstrip().startswith("["):   # a table: keys after it are not top-level
            break
        try:
            fm.update(tomllib.loads(line))
        except tomllib.TOMLDecodeError:
            pass
    return _norm(fm)


def _norm(v):
    if isinstance(v, dict):
        return {str(k): _norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    return str(v)  # dates etc.


def _toml_frontmatter(text: str) -> tuple[dict, int, str | None] | None:
    start = _TOML_FM_OPEN.match(text)
    if start is None:
        return None

    first = None
    for close in _TOML_FM_CLOSE.finditer(text, start.end()):
        raw = text[start.end():close.start()]
        try:
            return _norm(tomllib.loads(raw)), close.end(), None
        except Exception as e:
            if first is None:
                first = (raw, close.end(), e)
    if first is None:
        return None
    # No candidate parsed: keep the original error, recovery and body boundary.
    raw, end, error = first
    msg = str(error).splitlines()[0] if str(error) else type(error).__name__
    return _lenient_toml(raw), end, f"frontmatter does not parse: {msg}"


def parse(text: str, name: str) -> Doc:
    fm, body, err, has, end_line = {}, text, None, False, 0
    m = _FM.match(text)
    if m:
        has = True
        body = text[m.end():]
        end_line = text.count("\n", 0, m.end()) + 1
        try:
            data = yaml.load(m.group(1), Loader=_Loader)
            if data is None:
                data = {}
            if not isinstance(data, dict):
                raise ValueError("frontmatter is not a mapping")
            fm = _norm(data)
        except Exception as e:  # yaml.YAMLError or ValueError
            err = f"frontmatter does not parse: {str(e).splitlines()[0] if str(e) else type(e).__name__}"
            fm = _lenient(m.group(1))
    else:
        # A delimiter-looking line inside a multiline TOML string isn't the end.
        mt = _toml_frontmatter(text)
        if mt is not None:
            fm, end, err = mt
            has = True
            body = text[end:]
            end_line = text.count("\n", 0, end) + 1
    title = str(fm.get("title") or "").strip()
    if not title:
        h = re.search(r"^#\s+(.+)$", body, re.M)
        title = h.group(1).strip() if h else os.path.splitext(name)[0].replace("-", " ")
    t = fm.get("tags", "")
    if isinstance(t, list):
        t = " ".join(str(x) for x in t)
    tags = re.sub(r"[\[\]\"',]", " ", str(t or ""))
    return Doc(title, tags, fm, body, has, err, end_line)


def fm_json(fm: dict) -> str:
    return json.dumps(fm, default=str, ensure_ascii=False)


def slugify(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return s[:80].rstrip("-")
