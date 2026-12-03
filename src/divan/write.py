"""divan new: create an entry from a collection template."""
import datetime
import re
from pathlib import Path

from .config import ConfigError, Context, Corpus
from .doc import slugify
from .safe import contain


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _fill(pattern: str, values: dict[str, str], what: str, as_path: bool) -> str:
    """Replace {name} placeholders. Values that become path parts may not contain a slash or be dots."""
    def sub(m):
        k = m.group(1)
        if k not in values:
            raise ConfigError(f"{what} needs {{{k}}}: set it with --var {k}=VALUE or [vars] {k} in the user config")
        v = values[k]
        if as_path and (not v or "/" in v or "\\" in v or v in (".", "..")):
            raise ConfigError(f"{{{k}}} = {v!r} cannot be part of a path")
        return v
    return re.sub(r"\{(\w+)\}", sub, pattern)


def new_entry(ctx: Context, corpus: Corpus, title: str, collection: str | None, subdir: str | None,
              variables: dict[str, str] | None = None) -> Path:
    cfg = corpus.cfg
    col = None
    if collection:
        col = cfg.collection(collection)
        if col is None:
            known = ", ".join(c.name for c in cfg.collections) or "none declared"
            raise ConfigError(f"corpus '{corpus.name}' has no collection '{collection}' ({known})")
    slug = slugify(title)
    if not slug:
        raise ConfigError("title has no letters or digits to make a filename from")
    date = datetime.date.today().isoformat()
    values = {**ctx.vars, **(variables or {}), "slug": slug, "date": date, "title": title}
    rel_dir = col.base_dir() if col else ""
    if subdir:
        rel_dir = f"{rel_dir}/{subdir}" if rel_dir else subdir
    elif col and col.dir:
        rel_dir = _fill(col.dir, values, f"collection '{col.name}' dir", True)
    parts = [p for p in rel_dir.split("/") if p]
    if ".." in parts or Path(rel_dir).is_absolute():
        raise ConfigError("--dir must stay inside the corpus")
    folder = corpus.root.joinpath(*parts)
    contain(corpus.root, folder, "output folder")
    if col and col.template:
        tpl = contain(corpus.root, corpus.root / col.template, "template")
        if not tpl.is_file():
            raise ConfigError(f"template not found: {tpl}")
        text = tpl.read_text(encoding="utf-8")
        text = re.sub(r"\{\{(\w+)\}\}", lambda m: values.get(m.group(1), m.group(0)), text)
    else:
        text = f"---\ntitle: {_q(title)}\ndate: {date}\n---\n\n# {title}\n\n"
    fname = _fill(col.filename, values, f"collection '{col.name}' filename", True) if col else f"{slug}.md"
    if not fname or "/" in fname or fname in (".", ".."):
        raise ConfigError(f"filename {fname!r} must be a plain file name")
    dest = folder / fname
    contain(corpus.root, dest.parent, "output folder")
    if dest.is_symlink():
        raise ConfigError(f"refusing to write through symlink: {dest}")
    folder.mkdir(parents=True, exist_ok=True)
    contain(corpus.root, folder, "output folder")
    try:
        with open(dest, "x", encoding="utf-8") as fh:  # exclusive: never overwrite
            fh.write(text)
    except FileExistsError:
        raise ConfigError(f"refusing to overwrite existing file: {dest}") from None
    return dest
