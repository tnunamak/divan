"""divan check: frontmatter, required fields, and strict leak rules for shared corpora."""
import fnmatch
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .config import ConfigError, Context, Corpus
from .doc import parse
from .index import walk_md
from .safe import contain


@dataclass
class Finding:
    corpus: str
    path: str
    line: int
    severity: str  # "error" | "warn"
    rule: str
    message: str


def _red(s: str) -> str:
    return s[:4] + "..." if len(s) > 8 else "..."


LOCAL_PATH = re.compile(r"(?<![\w/.:~-])(?:/home/[\w.-]+|/Users/[\w.-]+|~/[\w.-]*|[A-Za-z]:[/\\]Users[/\\][\w.-]+)")
IPV4 = re.compile(r"(?<![\w.])((?:\d{1,3})\.(?:\d{1,3})\.(?:\d{1,3})\.(?:\d{1,3}))(?![\w.]*\d)")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?![\w-])")
SAFE_EMAIL = ["*@example.com", "*@*.example.com", "*@example.org", "*@*.example.org",
              "*@example.net", "*@*.example.net", "*.example", "*.test", "*.invalid"]
# generic by default (documentation often says ~/.claude or 192.168.1.1); the denylist catches real ones
DEFAULT_SEVERITY = {"local-path": "warn", "private-ip": "warn"}
SECRETS = [
    ("private key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("OpenAI/Anthropic-style key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}")),
    ("assigned credential", re.compile(r"(?i)(?:password|token)\s*=\s*[\"']?([^\s\"']{16,})")),
]
PLACEHOLDER = re.compile(r"(?i)example|your|secret|passw|hunter|dummy|sample|fake|test|demo|xxx|changeme|placeholder|redacted|[<>{}$.…*]|^(.)\1+$")


def _entropy(s: str) -> float:
    return -sum(s.count(c) / len(s) * math.log2(s.count(c) / len(s)) for c in set(s))


def _real_secret(what: str, m) -> bool:
    if what == "assigned credential":
        v = m.group(1)
        return (not PLACEHOLDER.search(v) and any(c.isdigit() for c in v)
                and any(c.isalpha() for c in v) and _entropy(v) >= 3.5)
    if what.startswith("OpenAI"):
        return any(c.isdigit() for c in m.group(0))
    return True
CORPUS_LINK = re.compile(
    r"(?<![\w/:.-])([A-Za-z][\w-]*):((?:[\w.-]+/)*[\w.-]+\.md)\b|\]\(\s*([A-Za-z][\w-]*):([^)\s]+)\s*\)")


def _private_ip(m) -> bool:
    try:
        o = [int(x) for x in m.split(".")]
    except ValueError:
        return False
    if len(o) != 4 or any(x > 255 for x in o):
        return False
    return (o[0] == 10 or (o[0] == 172 and 16 <= o[1] <= 31)
            or (o[0] == 192 and o[1] == 168) or (o[0] == 169 and o[1] == 254))


def load_denylist(path: Path | None):
    if not path or not path.is_file():
        return []
    out = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        try:
            rx = re.compile(s, re.I)
        except re.error:
            rx = None
        out.append((i, s.lower(), rx))
    return out


def leak_findings(corpus: str, rel: str, text: str, allow_emails, corpus_names, shared_names,
                  denylist, severity=None):
    out = []
    sev = {**DEFAULT_SEVERITY, **(severity or {})}

    def add(line, rule, msg):
        level = "error" if rule == "denylist" else sev.get(rule, "error")
        if level != "off":
            out.append(Finding(corpus, rel, line, level, rule, msg))

    for ln, line in enumerate(text.splitlines(), 1):
        for m in LOCAL_PATH.finditer(line):
            add(ln, "local-path", f"absolute local path '{m.group(0)}'")
        for m in IPV4.finditer(line):
            if _private_ip(m.group(1)):
                add(ln, "private-ip", f"private-range IP address {m.group(1)}")
        for m in EMAIL.finditer(line):
            e = m.group(0)
            if not any(fnmatch.fnmatch(e.lower(), a.lower()) for a in [*SAFE_EMAIL, *allow_emails]):
                add(ln, "email", f"email address {e} (allow it in divan.toml [check] allow_emails)")
        for what, rx in SECRETS:
            m = rx.search(line)
            if m and _real_secret(what, m):
                add(ln, "secret", f"possible {what}: {_red(m.group(0))}")
        for m in CORPUS_LINK.finditer(line):
            name = m.group(1) or m.group(3)
            if name not in corpus_names or name in shared_names:
                continue
            add(ln, "private-corpus-link",
                f"link to corpus '{name}', which is not marked shared (links are corpus:path)")
        for i, lit, rx in denylist:
            if lit in line.lower() or (rx and rx.search(line)):
                add(ln, "denylist", f"matches denylist entry #{i}")
    return out


def expand_files(root: Path, files: list[str]):
    """Corpus-relative file list; directories expand recursively to their .md files."""
    out = {}
    for f in files:
        full = root / f
        if full.is_dir():
            for rel, p in walk_md(full, only_indexable=False):
                r = (full / rel).relative_to(root).as_posix()
                out[r] = root / r
        else:
            out[f] = full
    return list(out.items())


def check_corpus(ctx: Context, corpus: Corpus, files: list[str] | None = None,
                 explain: bool = False, read=None):
    """Return (findings, explain_rows). files are paths relative to the corpus root.
    read(rel) -> bytes lets a caller hand over the exact bytes to inspect."""
    cfg = corpus.cfg
    denylist = load_denylist(ctx.denylist_file) if cfg.shared else []
    shared = ctx.shared_names() | ({corpus.name} if cfg.shared else set())
    known = set(ctx.corpora) | set(cfg.private_corpora)
    if files is None:
        targets = [(rel, full) for rel, full in walk_md(corpus.root, only_indexable=False)]
    else:
        targets = expand_files(corpus.root, files)
    findings, rows = [], []
    for rel, full in sorted(targets):
        try:
            data = read(rel) if read else contain(corpus.root, full, "file").read_bytes()
            text = data.decode("utf-8", errors="replace")
        except (OSError, ConfigError) as e:
            findings.append(Finding(corpus.name, rel, 0, "error", "unreadable", str(e)))
            continue
        d = parse(text, full.name)
        if d.error:
            findings.append(Finding(corpus.name, rel, 1, "error", "frontmatter", d.error))
        matched = cfg.resolve(rel)
        rows.append({"path": rel, "collection": matched[0].name if matched else None,
                     "all": [c.name for c in matched]})
        if len(matched) > 1:
            findings.append(Finding(corpus.name, rel, 1, "warn", "multiple-collections",
                                    "matched by several collections: " + ", ".join(c.name for c in matched)
                                    + f" (using {matched[0].name})"))
        if matched and not d.error:
            col = matched[0]
            missing = [k for k in col.required
                       if d.fm.get(k) in (None, "", []) ]
            if missing:
                findings.append(Finding(corpus.name, rel, 1, col.severity, "required",
                                        f"collection '{col.name}' requires: {', '.join(missing)}"))
        if cfg.shared:
            findings += leak_findings(corpus.name, rel, text, cfg.allow_emails, known, shared, denylist, cfg.severity)
    return findings, rows


def findings_json(fs):
    return [asdict(f) for f in fs]
