"""divan new: create an entry from a collection template."""
import datetime
from pathlib import Path

from .config import ConfigError, Context, Corpus
from .doc import slugify
from .safe import contain


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def new_entry(ctx: Context, corpus: Corpus, title: str, collection: str | None, subdir: str | None) -> Path:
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
    rel_dir = col.base_dir() if col else ""
    if subdir:
        rel_dir = f"{rel_dir}/{subdir}" if rel_dir else subdir
    parts = [p for p in rel_dir.split("/") if p]
    if ".." in parts or Path(rel_dir).is_absolute():
        raise ConfigError("--dir must stay inside the corpus")
    folder = corpus.root.joinpath(*parts)
    contain(corpus.root, folder, "output folder")
    date = datetime.date.today().isoformat()
    if col and col.template:
        tpl = contain(corpus.root, corpus.root / col.template, "template")
        if not tpl.is_file():
            raise ConfigError(f"template not found: {tpl}")
        text = tpl.read_text(encoding="utf-8")
        for k, v in {"{{title}}": title, "{{date}}": date, "{{slug}}": slug}.items():
            text = text.replace(k, v)
    else:
        text = f"---\ntitle: {_q(title)}\ndate: {date}\n---\n\n# {title}\n\n"
    dest = folder / f"{slug}.md"
    contain(corpus.root, dest.parent, "output folder")
    folder.mkdir(parents=True, exist_ok=True)
    contain(corpus.root, folder, "output folder")
    try:
        with open(dest, "x", encoding="utf-8") as fh:  # exclusive: never overwrite
            fh.write(text)
    except FileExistsError:
        raise ConfigError(f"refusing to overwrite existing file: {dest}") from None
    return dest
