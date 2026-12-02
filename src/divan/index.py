"""One FTS5 index per corpus, outside git, updated incrementally under a file lock."""
import contextlib
import fcntl
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .config import Corpus
from .doc import fm_json, parse
from .safe import is_inside

SKIP_DIRS = {".git", ".ishoo", "node_modules", "__pycache__", ".venv", ".worktrees"}
ROOT_DOCS = {"README.md", "AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md"}  # the corpus's own docs, at its root only
STALE_STATUSES = {"superseded", "repealed", "deprecated"}
BODY_CAP = 200_000
SCHEMA = 7


def is_excluded(rel: str, cfg) -> bool:
    """Skipped by default: the corpus's own root docs and its configured template files.
    A corpus adds more with `[corpus] exclude = [globs]`. Nested README.md files are entries."""
    if rel in ROOT_DOCS or (cfg is not None and (rel in cfg.templates() or cfg.excluded(rel))):
        return True
    return False


def walk_md(root: Path, cfg=None, only_indexable=True):
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS
                  and (not os.path.islink(os.path.join(dp, d)) or is_inside(root, os.path.join(dp, d)))]
        for fn in fns:
            if fn.endswith(".md"):
                full = Path(dp) / fn
                if only_indexable and is_excluded(full.relative_to(root).as_posix(), cfg):
                    continue
                if full.is_symlink() and not is_inside(root, full):
                    continue
                yield full.relative_to(root).as_posix(), full


@contextlib.contextmanager
def locked(db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(db_path) + ".lock", "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=60, isolation_level=None)
    db.execute("PRAGMA journal_mode=WAL")
    if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA:
        db.executescript("DROP TABLE IF EXISTS meta; DROP TABLE IF EXISTS fts; DROP TABLE IF EXISTS kv;")
        db.execute(f"PRAGMA user_version={SCHEMA}")
    db.execute("""CREATE TABLE IF NOT EXISTS meta(
        id INTEGER PRIMARY KEY, path TEXT UNIQUE, mtime_ns INTEGER, size INTEGER,
        title TEXT, fm TEXT, collection TEXT, searchable INTEGER, w REAL)""")
    db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
        title, tags, body, summary, tokenize='porter unicode61')""")
    db.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
    return db


def _kv(db, k):
    r = db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return r[0] if r else None


def _tag(cfg, rel):
    """(collection name, searchable, weight) for a path."""
    col = cfg.first(rel)
    depth_w = 1.0 if rel.count("/") <= 1 else 0.6  # entries outrank nested evidence files
    if col is None:
        return None, 1, depth_w
    return col.name, int(col.search), depth_w * col.weight


def _is_superseded(fm: dict) -> bool:
    status = str(fm.get("status") or "").strip().lower()
    if status in STALE_STATUSES:
        return True
    sup = fm.get("superseded_by")
    return bool(sup)


def refresh(db, corpus: Corpus):
    import json
    cfg = corpus.cfg
    db.execute("BEGIN IMMEDIATE")
    try:
        if _kv(db, "root") != str(corpus.root):
            db.execute("DELETE FROM meta")
            db.execute("DELETE FROM fts")
            db.execute("INSERT OR REPLACE INTO kv VALUES('root',?)", (str(corpus.root),))
        retag = _kv(db, "cfg") != cfg.fingerprint
        known = {r[0]: r[1:] for r in db.execute("SELECT path,mtime_ns,size,id,fm FROM meta")}
        seen = set()
        for rel, full in walk_md(corpus.root, corpus.cfg):
            try:
                st = full.stat()
            except OSError:
                continue
            seen.add(rel)
            old = known.get(rel)
            col, srch, w = _tag(cfg, rel)
            if old and old[0] == st.st_mtime_ns and old[1] == st.st_size:
                if retag:
                    old_fm = json.loads(old[3]) if old[3] else {}
                    eff_srch = 0 if _is_superseded(old_fm) else srch
                    db.execute("UPDATE meta SET collection=?,searchable=?,w=? WHERE id=?",
                               (col, eff_srch, w, old[2]))
                continue
            try:
                text = full.read_text(encoding="utf-8", errors="replace")[:BODY_CAP * 2]
            except OSError:
                continue
            d = parse(text, full.name)
            if _is_superseded(d.fm):
                srch = 0
            if old:
                db.execute("DELETE FROM fts WHERE rowid=?", (old[2],))
                db.execute("DELETE FROM meta WHERE id=?", (old[2],))
            cur = db.execute(
                "INSERT INTO meta(path,mtime_ns,size,title,fm,collection,searchable,w) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (rel, st.st_mtime_ns, st.st_size, d.title, fm_json(d.fm), col, srch, w))
            summary = str(d.fm.get("summary") or d.fm.get("description") or "")
            db.execute("INSERT INTO fts(rowid,title,tags,body,summary) VALUES(?,?,?,?,?)",
                       (cur.lastrowid, d.title, d.tags, d.body[:BODY_CAP], summary))
        for rel, (_, _, rid, _) in known.items():
            if rel not in seen:
                db.execute("DELETE FROM fts WHERE rowid=?", (rid,))
                db.execute("DELETE FROM meta WHERE id=?", (rid,))
        db.execute("INSERT OR REPLACE INTO kv VALUES('cfg',?)", (cfg.fingerprint,))
        db.execute("INSERT OR REPLACE INTO kv VALUES('updated',strftime('%s','now'))")
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


@contextlib.contextmanager
def session(ctx, corpus: Corpus, rebuild=False):
    """Index brought up to date and queried under one lock: nothing can swap the
    data between the freshness check and the query."""
    path = ctx.index_path(corpus)
    with locked(path):
        db = _connect(path)
        try:
            if rebuild:
                db.execute("DELETE FROM kv WHERE k='root'")
            refresh(db, corpus)
            yield db
        finally:
            db.close()


def terms(words):
    out = []
    for w in words:
        out += re.findall(r"[A-Za-z0-9_]+", w)
    return [t for t in out if len(t) > 1 or t.isdigit()]


@dataclass
class Hit:
    path: str
    title: str
    snippet: str
    collection: str | None


def search(db, ts, mode, collection=None, include_all=False, n=8, path_prefix=None):
    q = (" AND " if mode == "AND" else " OR ").join(f'"{t}"' for t in ts)
    where, params = "fts MATCH ?", [q]
    if collection:
        where += " AND m.collection = ?"
        params.append(collection)
    elif not include_all:
        where += " AND m.searchable = 1"
    if path_prefix:
        where += " AND m.path LIKE ?"
        params.append(path_prefix.strip("/") + "/%")
    total = db.execute(f"SELECT count(*) FROM fts JOIN meta m ON m.id=fts.rowid WHERE {where}",
                       params).fetchone()[0]
    rows = db.execute(
        f"""SELECT m.path, m.title, snippet(fts,2,'[',']','...',10), m.collection
            FROM fts JOIN meta m ON m.id=fts.rowid WHERE {where}
            ORDER BY bm25(fts,6.0,4.0,1.0,3.0) * m.w, m.path LIMIT ?""", params + [n]).fetchall()
    return total, [Hit(*r) for r in rows]


def find(db, words, **kw):
    """divan-find's query handling: all words must match; else fall back to any word."""
    ts = terms(words)
    if not ts:
        return 0, [], False
    total, hits = search(db, ts, "AND", **kw)
    if hits or len(ts) < 2:
        return total, hits, False
    total, hits = search(db, ts, "OR", **kw)
    return total, hits, bool(hits)


def listing(db):
    return db.execute("SELECT path,title,fm,collection,mtime_ns FROM meta ORDER BY path").fetchall()


def status(ctx, corpus: Corpus) -> dict:
    """Index freshness without creating or modifying anything."""
    p = ctx.index_path(corpus)
    out = {"index": str(p), "indexed": 0, "stale": None, "updated": None}
    if not p.exists():
        return out
    try:
        with locked(p):
            db = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=30)
            try:
                known = {r[0]: (r[1], r[2]) for r in db.execute("SELECT path,mtime_ns,size FROM meta")}
                upd = db.execute("SELECT v FROM kv WHERE k='updated'").fetchone()
                root = db.execute("SELECT v FROM kv WHERE k='root'").fetchone()
            finally:
                db.close()
    except sqlite3.Error:
        return out
    if not root or root[0] != str(corpus.root):
        return out
    out["indexed"] = len(known)
    out["updated"] = int(upd[0]) if upd and upd[0] else None
    stale, seen = 0, set()
    for rel, full in walk_md(corpus.root, corpus.cfg):
        seen.add(rel)
        st = full.stat()
        if known.get(rel) != (st.st_mtime_ns, st.st_size):
            stale += 1
    stale += len(set(known) - seen)
    out["stale"] = stale
    return out
