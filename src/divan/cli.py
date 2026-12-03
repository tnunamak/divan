"""divan command line."""
import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

from . import index as ix
from .check import check_corpus, findings_json
from .config import ConfigError, Context, load_context
from .land import land
from .safe import is_inside
from .write import new_entry


def _common():
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--profile", help="profile name (default: $DIVAN_PROFILE, then 'default')")
    p.add_argument("--path", help="work on one repo directly, without user config (CI)")
    return p


def _emit(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def _auto_pull(ctx: Context):
    from . import pull, settings
    try:
        pull.maybe_start(ctx, settings.values()["auto_pull"])
    except Exception:
        pass


def cmd_find(ctx: Context, a):
    corpora = ctx.select(a.corpus)
    _auto_pull(ctx)
    sections = []
    for c in corpora:
        with ix.session(ctx, c, rebuild=a.rebuild) as db:
            total, hits, weak = ix.find(db, a.query, collection=a.collection, include_all=a.all, n=a.n)
        sections.append((c, total, hits, weak))
    if a.json:
        _emit({"profile": ctx.profile, "query": " ".join(a.query), "corpora": [
            {"corpus": c.name, "total": t, "weak": w, "hits": [
                {"corpus": c.name, "path": h.path, "title": h.title, "collection": h.collection,
                 "snippet": re.sub(r"\s+", " ", h.snippet).strip()} for h in hits]}
            for c, t, hits, w in sections]})
        return 0
    if not ix.terms(a.query):
        print("divan: no searchable words in query", file=sys.stderr)
        return 2
    for c, total, hits, weak in sections:
        print(f"== {c.name}" + (" (weak match: no entry has all words; showing entries with any word)" if weak else ""))
        if not hits:
            print("no match; try synonyms or fewer words")
        for h in hits:
            snip = re.sub(r"\s+", " ", h.snippet).strip()[:90]
            title = h.title if len(h.title) <= 90 else h.title[:87] + "..."
            print(f"{c.name}:{h.path} | {title} | {snip}")
        if total > len(hits):
            print(f"{total - len(hits)} more; add terms, or use -n, --collection, --all")
    return 0


def cmd_new(ctx: Context, a):
    name = a.corpus or ctx.write
    if not name:
        raise ConfigError(f"profile '{ctx.profile}' has no write corpus; pass --corpus")
    c = ctx.select([name])[0]
    variables = {}
    for v in a.var or []:
        if "=" not in v:
            raise ConfigError(f"--var wants key=value, got '{v}'")
        k, val = v.split("=", 1)
        variables[k] = val
    dest = new_entry(ctx, c, a.title, a.collection, a.dir, variables)
    rel = dest.relative_to(c.root).as_posix()
    col = c.cfg.first(rel)
    if a.collection and (col is None or col.name != a.collection):
        print(f"note: {rel} does not match the paths of collection '{a.collection}'", file=sys.stderr)
    with ix.session(ctx, c):
        pass
    print(dest)
    g = c.guide_file()
    if g is not None:
        print(f"guide: divan guide {c.name}  ({g.relative_to(c.root).as_posix()})", file=sys.stderr)
    return 0


def cmd_land(ctx: Context, a):
    land(ctx, a.files, a.m, log=lambda s: print(s, file=sys.stderr))
    return 0


def _locate(c, f):
    """Corpus-relative path of f (cwd-relative or corpus-relative), or None if f is not inside c."""
    cands = [Path(f).expanduser().absolute(), c.root / f]
    for p in cands:
        if os.path.lexists(p) and is_inside(c.root, p):
            return os.path.relpath(os.path.realpath(p), c.root).replace(os.sep, "/")
    return None


def cmd_check(ctx: Context, a):
    corpora = ctx.select(a.corpus)
    per = {}
    for f in a.files:
        homes = [(c, r) for c in corpora if (r := _locate(c, f)) is not None]
        if not homes:
            raise ConfigError(f"{f}: not an existing file inside a corpus of profile '{ctx.profile}'")
        for c, r in homes:
            per.setdefault(c.name, []).append(r)
    if a.files:
        corpora = [c for c in corpora if c.name in per]
    allf, rows_all = [], []
    for c in corpora:
        fs, rows = check_corpus(ctx, c, per.get(c.name) if a.files else None, a.explain)
        allf += fs
        rows_all += [dict(r, corpus=c.name) for r in rows]
    errors = sum(f.severity == "error" for f in allf)
    if a.json:
        _emit({"errors": errors, "warnings": len(allf) - errors, "findings": findings_json(allf),
               **({"explain": rows_all} if a.explain else {})})
    else:
        if a.explain:
            for r in rows_all:
                extra = f"  (also: {', '.join(r['all'][1:])})" if len(r["all"]) > 1 else ""
                print(f"{r['corpus']}:{r['path']} -> {r['collection'] or '(no collection)'}{extra}")
        for f in allf:
            print(f"{f.severity}: {f.corpus}:{f.path}:{f.line}: {f.rule}: {f.message}")
        print(f"{errors} error(s), {len(allf) - errors} warning(s)")
    return 1 if errors else 0


def _matches(fm, k, v):
    x = fm.get(k)
    if isinstance(x, list):
        return v in [str(i) for i in x]
    return x is not None and str(x) == v


def _since(spec: str) -> datetime.date:
    m = re.fullmatch(r"(\d+)([dwm])", spec.strip())
    if not m:
        raise ConfigError(f"--since wants a span like 7d, 2w or 3m, got '{spec}'")
    days = int(m.group(1)) * {"d": 1, "w": 7, "m": 30}[m.group(2)]
    return datetime.date.today() - datetime.timedelta(days=days)


def _entry_date(fm: dict, mtime_ns: int) -> datetime.date:
    """Newest of the entry's date/updated/created fields; the file's mtime when it has none."""
    found = []
    for k in ("date", "updated", "created"):
        try:
            found.append(datetime.date.fromisoformat(str(fm.get(k))[:10]))
        except ValueError:
            pass
    return max(found) if found else datetime.date.fromtimestamp(mtime_ns / 1e9)


def cmd_guide(ctx: Context, a):
    if a.corpus:
        c = ctx.select([a.corpus])[0]
    elif ctx.write:
        c = ctx.select([ctx.write])[0]
    elif len(ctx.corpora) == 1:
        c = next(iter(ctx.corpora.values()))
    else:
        raise ConfigError(f"name a corpus: {', '.join(ctx.corpora) or 'none in this profile'}")
    f = c.guide_file()
    if f is None:
        raise ConfigError(f"corpus '{c.name}' has no guide (set [corpus] guide in divan.toml, "
                          "or add AGENTS.md, CLAUDE.md or README.md)")
    sys.stdout.write(f.read_text(encoding="utf-8"))
    return 0


_STOP = set("the a an and or of for to in on with from by is are as at be this that how what why when into over via vs not no".split())


def _tags(fm: dict) -> list[str]:
    t = fm.get("tags")
    if isinstance(t, str):
        t = t.split(",")
    return [str(x).strip().lower() for x in t or [] if str(x).strip()]


def _topics(ctx: Context, a) -> list[dict]:
    """One row per top-level folder: entry count and the 3 commonest tags (else title words)."""
    from collections import Counter
    out = []
    for c in ctx.select(a.corpus):
        with ix.session(ctx, c) as db:
            rows = ix.listing(db)
        groups: dict[str, list] = {}
        for path, title, fmj, col, mtime_ns in rows:
            if a.collection and col != a.collection:
                continue
            top = path.split("/", 1)[0] if "/" in path else "(root)"
            groups.setdefault(top, []).append((title, json.loads(fmj)))
        for top, items in sorted(groups.items()):
            tags = Counter(t for _, fm in items for t in set(_tags(fm)))
            if not tags:
                tags = Counter(w for title, _ in items for w in set(re.findall(r"[a-z][a-z0-9-]{3,}", title.lower()))
                               if w not in _STOP)
            top3 = [k for k, _ in sorted(tags.items(), key=lambda kv: (-kv[1], kv[0]))[:3]]
            out.append({"corpus": c.name, "folder": top, "entries": len(items), "keywords": top3})
    return out


def cmd_list(ctx: Context, a):
    if a.topics:
        rows = _topics(ctx, a)
        if a.json:
            _emit(rows)
        else:
            for r in rows:
                print(f"{r['corpus']}:{r['folder']} | {r['entries']} entries | {', '.join(r['keywords'])}")
        return 0
    where = []
    for w in a.where or []:
        if "=" not in w:
            raise ConfigError(f"--where wants key=value, got '{w}'")
        where.append(tuple(w.split("=", 1)))
    fields = [f for f in (a.fields or "").split(",") if f]
    cutoff = _since(a.since) if a.since else None
    out = []
    for c in ctx.select(a.corpus):
        with ix.session(ctx, c) as db:
            rows = ix.listing(db)
        for path, title, fmj, col, mtime_ns in rows:
            if a.collection and col != a.collection:
                continue
            fm = json.loads(fmj)
            if cutoff and _entry_date(fm, mtime_ns) < cutoff:
                continue
            if all(_matches(fm, k, v) for k, v in where):
                out.append({"corpus": c.name, "path": path, "title": title, "collection": col,
                            **{f: fm.get(f) for f in fields}})
    if a.json:
        _emit(out)
        return 0
    for e in out:
        extra = "".join(f" | {f}={e[f]}" for f in fields if e[f] is not None)
        print(f"{e['corpus']}:{e['path']} | {e['title']}{extra}")
    return 0


def cmd_corpora(ctx: Context, a):
    from . import pull
    info = []
    for c in ctx.corpora.values():
        st = ix.status(ctx, c)
        cfg = c.cfg
        info.append({"name": c.name, "path": str(c.root), "remote": c.remote, "shared": cfg.shared,
                     "write": c.name == ctx.write,
                     "collections": [{"name": k.name, "path": k.paths, "weight": k.weight,
                                      "search": k.search} for k in cfg.collections],
                     "pull": pull.last(c), **st})
    if a.json:
        _emit({"profile": ctx.profile, "write": ctx.write, "corpora": info})
        return 0
    print(f"profile: {ctx.profile}   write: {ctx.write or '(none)'}")
    for i in info:
        flags = ", ".join(x for x in ("shared" if i["shared"] else "", "write" if i["write"] else "") if x)
        print(f"- {i['name']}  {i['path']}" + (f"  [{flags}]" if flags else ""))
        if i["remote"]:
            print(f"    remote: {i['remote']}")
        for k in i["collections"]:
            print(f"    collection {k['name']}: {', '.join(k['path'])}"
                  + ("" if k["search"] else "  (not in default search)"))
        p = i["pull"]
        if p:
            ok = datetime.datetime.fromtimestamp(p["ok"]).strftime("%Y-%m-%d %H:%M") if p.get("ok") else "never"
            print(f"    pull: {p['status']}: {p['message']}  (last up to date: {ok})")
        if i["updated"] is None:
            print("    index: not built yet")
        else:
            when = datetime.datetime.fromtimestamp(i["updated"]).strftime("%Y-%m-%d %H:%M")
            print(f"    index: {i['indexed']} files, updated {when}, {i['stale']} stale")
    return 0


def cmd_pull(ctx: Context, a):
    from . import pull
    results = pull.pull(ctx, a.corpus)
    if a.json:
        _emit({"profile": ctx.profile, "corpora": [r.__dict__ for r in results]})
    elif not a.quiet:
        for r in results:
            print(f"{r.corpus}: {r.status}: {r.message}")
    return 1 if any(r.status == "failed" for r in results) else 0


def cmd_skill(ctx, a):
    from importlib.resources import files
    sys.stdout.write(files("divan").joinpath("SKILL.md").read_text(encoding="utf-8"))
    return 0


def cmd_hook(ctx, a):
    from . import hooks
    return hooks.main(a.agent, a.event)


def cmd_join(ctx, a):
    from .join import join
    return join(a.url, a.path, a.name, a.author, allow_local=a.allow_local)


def cmd_agent_setup(ctx, a):
    from .agent import setup
    return setup(a.status, a.json, a.client, a.yes, a.remove)


def cmd_agent_config(ctx, a):
    from . import settings
    from .hooks import state_dir_check
    eff = settings.effective()
    problem = state_dir_check(fix=False)
    if a.json:
        _emit({"config": str(settings.config_path()),
               "settings": {k: {"value": v, "source": src} for k, (v, src) in eff.items()},
               "state_problem": problem})
        return 0
    print(f"config: {settings.config_path()}   (DIVAN_AGENT=off turns every hook off)")
    for k, (v, src) in eff.items():
        shown = ("on" if v else "off") if isinstance(v, bool) else (v if v != "" else '""')
        print(f"{k:17} {shown:11} {src:9} {settings.SPEC[k][2]}")
    if problem:
        print("WARNING: " + problem)
    return 0


def cmd_agent_set(ctx, a):
    from . import settings
    value, cfg = settings.set_value(a.key, a.value)
    print(f"{a.key} = {value if not isinstance(value, bool) else ('on' if value else 'off')}  ({cfg})")
    return 0


def build_parser():
    ap = argparse.ArgumentParser(prog="divan", description="Search and write markdown knowledge-base repos.")
    from . import __version__
    ap.add_argument("--version", action="version", version=f"divan {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    cm = _common()

    p = sub.add_parser("find", parents=[cm], help="ranked full-text search, grouped per corpus")
    p.add_argument("query", nargs="+")
    p.add_argument("--corpus", action="append", help="limit to a corpus (repeatable)")
    p.add_argument("--collection")
    p.add_argument("--all", action="store_true", help="include collections with search = false")
    p.add_argument("-n", type=int, default=8, help="hits per corpus (default 8)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--rebuild", action="store_true", help="drop and rebuild the index")
    p.set_defaults(fn=cmd_find)

    p = sub.add_parser("new", parents=[cm], help="create an entry from a collection template")
    p.add_argument("--corpus")
    p.add_argument("--collection")
    p.add_argument("--title", required=True)
    p.add_argument("--dir", help="subfolder inside the collection folder (replaces the collection's dir pattern)")
    p.add_argument("--var", action="append", metavar="KEY=VALUE", help="value for a {key} placeholder (repeatable)")
    p.set_defaults(fn=cmd_new)

    p = sub.add_parser("land", parents=[cm], help="commit exactly these files on the remote branch and push")
    p.add_argument("files", nargs="+")
    p.add_argument("-m", required=True, help="commit message")
    p.set_defaults(fn=cmd_land)

    p = sub.add_parser("check", parents=[cm], help="frontmatter, required fields, leak rules")
    p.add_argument("files", nargs="*")
    p.add_argument("--corpus", action="append")
    p.add_argument("--explain", action="store_true", help="show which collection each file resolved to")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("list", parents=[cm], help="list entries with frontmatter fields")
    p.add_argument("--corpus", action="append")
    p.add_argument("--collection")
    p.add_argument("--where", action="append", metavar="KEY=VALUE")
    p.add_argument("--topics", action="store_true",
                   help="one line per top-level folder: entry count and its top 3 tags (else title words)")
    p.add_argument("--since", metavar="SPAN", help="only entries dated within a span such as 7d, 2w or 3m "
                   "(frontmatter date/updated/created, else file mtime)")
    p.add_argument("--fields", help="comma-separated frontmatter fields to show")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("guide", parents=[cm], help="print a corpus's guide (how to write to it)")
    p.add_argument("corpus", nargs="?")
    p.set_defaults(fn=cmd_guide)

    p = sub.add_parser("corpora", parents=[cm], help="show the active profile and its corpora")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_corpora)
    p = sub.add_parser("pull", parents=[cm], help="update corpus clones from their remotes (fast-forward only; keeps local work)")
    p.add_argument("--corpus", action="append", help="limit to a corpus (repeatable)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true", help="print nothing (the background pull uses this)")
    p.set_defaults(fn=cmd_pull)
    p = sub.add_parser("skill", help="print the agent skill (SKILL.md) to install in an agent harness")
    p.set_defaults(fn=cmd_skill, needs_config=False)
    p = sub.add_parser("join", help="clone a knowledge-base repo and register it in your config")
    p.add_argument("url", help="git URL of the repo")
    p.add_argument("--path", help="where to clone it (default: ~/divan/<name>)")
    p.add_argument("--name", help="corpus name (default: the repo name)")
    p.add_argument("--author", help="set [vars] author, used by `divan new`, if not already set")
    p.add_argument("--allow-local", action="store_true",
                   help="also accept a local path or file:// URL (default: https and ssh only)")
    p.set_defaults(fn=cmd_join, needs_config=False)

    p = sub.add_parser("agent", help="set up your coding agents")
    asub = p.add_subparsers(dest="agent_cmd", required=True)
    p = asub.add_parser("setup", help="install the divan plugin into each detected agent (Claude Code, Codex, Antigravity)")
    p.add_argument("--status", action="store_true", help="show what is installed, change nothing")
    p.add_argument("--json", action="store_true", help="print the plan as JSON, change nothing")
    p.add_argument("--client", action="append", choices=["claude", "codex", "antigravity"], help="only this agent (repeatable)")
    p.add_argument("-y", "--yes", action="store_true", help="do not ask before running")
    p.add_argument("--remove", action="store_true", help="uninstall the plugin instead")
    p.set_defaults(fn=cmd_agent_setup, needs_config=False)

    p = asub.add_parser("config", help="show the effective hook settings and where each came from")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_agent_config, needs_config=False)
    p = asub.add_parser("set", help="change one hook setting in your config (keeps the rest of the file)")
    p.add_argument("key")
    p.add_argument("value")
    p.set_defaults(fn=cmd_agent_set, needs_config=False)

    p = sub.add_parser("hook", help="agent hook entry point (called by the plugin; reads JSON on stdin)")
    p.add_argument("agent", choices=["claude", "codex", "antigravity"])
    p.add_argument("event", choices=["SessionStart", "PreToolUse", "PostToolUse", "PreCompact", "Stop"])
    p.set_defaults(fn=cmd_hook, needs_config=False)
    return ap


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        if not getattr(a, "needs_config", True):
            return a.fn(None, a)
        ctx = load_context(a.profile, a.path)
        return a.fn(ctx, a)
    except ConfigError as e:
        print(f"divan: {e}", file=sys.stderr)
        return 2
