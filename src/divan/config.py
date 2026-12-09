"""User config (corpora, profiles) and per-corpus divan.toml."""
import functools
import hashlib
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG = "~/.config/divan/config.toml"
DEFAULT_CACHE = "~/.cache/divan"


LEAK_RULES = ("local-path", "private-ip", "email", "secret", "private-corpus-link")


class ConfigError(Exception):
    pass


@functools.lru_cache(maxsize=256)
def glob_re(g: str) -> re.Pattern:
    if g.endswith("/"):
        g += "**"
    out, i = "", 0
    while i < len(g):
        if g.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif g.startswith("**", i):
            out += ".*"
            i += 2
        elif g[i] == "*":
            out += "[^/]*"
            i += 1
        elif g[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(g[i])
            i += 1
    return re.compile("^" + out + "$")


@dataclass
class Collection:
    name: str
    paths: list[str]
    template: str | None = None
    required: list[str] = field(default_factory=list)
    severity: str = "warn"
    weight: float = 1.0
    search: bool = True
    filename: str = "{slug}.md"   # what `divan new` calls the file
    dir: str | None = None        # folder pattern for `divan new`, relative to the corpus root

    def __post_init__(self):
        self._res = [glob_re(p) for p in self.paths]

    def matches(self, rel: str) -> bool:
        return any(r.match(rel) for r in self._res)

    def base_dir(self) -> str:
        """Static folder prefix of the first path glob (where `divan new` writes)."""
        parts = []
        for seg in self.paths[0].split("/")[:-1]:
            if re.search(r"[*?\[]", seg):
                break
            parts.append(seg)
        return "/".join(parts)


@dataclass
class CorpusConfig:
    name: str | None = None
    shared: bool = False
    guide: str | None = None
    exclude: list[str] = field(default_factory=list)
    allow_emails: list[str] = field(default_factory=list)
    private_corpora: list[str] = field(default_factory=list)
    severity: dict[str, str] = field(default_factory=dict)
    collections: list[Collection] = field(default_factory=list)
    fingerprint: str = ""

    def templates(self) -> set[str]:
        return {c.template for c in self.collections if c.template}

    def excluded(self, rel: str) -> bool:
        return any(glob_re(g).match(rel) for g in self.exclude)

    def resolve(self, rel: str) -> list[Collection]:
        return [c for c in self.collections if c.matches(rel)]

    def first(self, rel: str) -> Collection | None:
        r = self.resolve(rel)
        return r[0] if r else None

    def collection(self, name: str) -> Collection | None:
        return next((c for c in self.collections if c.name == name), None)


def _list(v, what) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        return v
    raise ConfigError(f"{what} must be a string or list of strings")


def load_corpus_config(root: Path) -> CorpusConfig:
    p = root / "divan.toml"
    if not p.is_file():
        return CorpusConfig()
    from .safe import contain
    raw = contain(root, p, "divan.toml").read_bytes()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"{p}: {e}") from e
    cc = CorpusConfig(fingerprint=hashlib.sha1(raw).hexdigest())
    corpus = data.get("corpus", {})
    cc.name = corpus.get("name")
    cc.shared = bool(corpus.get("shared", False))
    cc.exclude = _list(corpus.get("exclude"), "[corpus] exclude")
    if corpus.get("guide") is not None:
        if not isinstance(corpus["guide"], str):
            raise ConfigError(f"{p}: [corpus] guide must be a file path")
        cc.guide = corpus["guide"]
    chk = data.get("check", {})
    cc.allow_emails = _list(chk.get("allow_emails"), "[check] allow_emails")
    cc.private_corpora = _list(chk.get("private_corpora"), "[check] private_corpora")
    for rule, lvl in chk.get("severity", {}).items():
        if rule not in LEAK_RULES or lvl not in ("error", "warn", "off"):
            raise ConfigError(f"{p}: [check.severity] {rule} = {lvl!r}: rule must be one of "
                              f"{', '.join(LEAK_RULES)}; level error, warn or off")
        cc.severity[rule] = lvl
    for i, c in enumerate(data.get("collections", [])):
        if "name" not in c or "path" not in c:
            raise ConfigError(f"{p}: collection #{i + 1} needs name and path")
        sev = c.get("severity", "warn")
        if sev not in ("warn", "error"):
            raise ConfigError(f"{p}: collection {c['name']}: severity must be warn or error")
        cc.collections.append(Collection(
            name=c["name"], paths=_list(c["path"], "path"), template=c.get("template"),
            required=_list(c.get("required"), "required"), severity=sev,
            weight=float(c.get("weight", 1.0)), search=bool(c.get("search", True)),
            filename=c.get("filename", "{slug}.md"), dir=c.get("dir")))
    return cc


@dataclass
class Corpus:
    name: str
    root: Path
    remote: str | None = None
    branch: str | None = None
    _cfg: CorpusConfig | None = None

    @property
    def cfg(self) -> CorpusConfig:
        if self._cfg is None:
            self._cfg = load_corpus_config(self.root)
        return self._cfg


    def guide_file(self) -> Path | None:
        """The corpus guide: [corpus] guide, else AGENTS.md, CLAUDE.md, README.md (first that exists)."""
        from .safe import contain
        for rel in ([self.cfg.guide] if self.cfg.guide else ["AGENTS.md", "CLAUDE.md", "README.md"]):
            f = self.root / rel
            if f.is_file():
                return contain(self.root, f, "guide")
            if self.cfg.guide:
                raise ConfigError(f"corpus '{self.name}': guide file {rel} does not exist")
        return None


@dataclass
class Context:
    profile: str
    corpora: dict[str, Corpus]
    write: str | None
    cache_dir: Path
    denylist_file: Path | None = None
    path_mode: bool = False
    vars: dict[str, str] = field(default_factory=dict)  # defaults for {placeholders} in `divan new`

    def select(self, names: list[str] | None) -> list[Corpus]:
        if not names:
            return list(self.corpora.values())
        out = []
        for n in names:
            if n not in self.corpora:
                raise ConfigError(
                    f"corpus '{n}' is not in profile '{self.profile}' "
                    f"(its corpora: {', '.join(self.corpora) or 'none'})")
            out.append(self.corpora[n])
        return out

    def shared_names(self) -> set[str]:
        return {n for n, c in self.corpora.items() if c.cfg.shared}

    def index_path(self, c: Corpus) -> Path:
        """One cache file per (profile, canonical root), never per name."""
        h = hashlib.sha1(f"{self.profile}\0{c.root}".encode()).hexdigest()[:12]
        return self.cache_dir / f"{c.name}-{h}.sqlite"


def _expand(p: str, base: Path | None = None) -> Path:
    q = Path(os.path.expanduser(p))
    return q if q.is_absolute() or base is None else base / q


def _check_cache(cache: Path, corpora: dict) -> None:
    rc = os.path.realpath(cache)
    for c in corpora.values():
        root = os.path.realpath(c.root)
        if rc == root or rc.startswith(root + os.sep):
            raise ConfigError(f"cache directory {cache} is inside corpus '{c.name}'; "
                              "set DIVAN_CACHE to a folder outside every corpus")


def _matches_resolved_root(path: Path, folders: list[str]) -> bool:
    # Resolve only the literal prefix; don't expand a glob or traverse its matches.
    parts = path.parts
    tail = next((i for i, part in enumerate(parts) if "*" in part or "?" in part), len(parts))
    try:
        prefix = Path(*parts[:tail]).resolve().as_posix()
    except (OSError, RuntimeError, ValueError):
        # Inaccessible path, symlink loop, or a NUL in the configured root:
        # none of these can be the folder divan is running in, so no match.
        return False
    suffix = "/".join(parts[tail:])
    if os.name == "nt":
        prefix, suffix = prefix.lower(), suffix.lower()
    if not suffix:
        return prefix in folders
    # The resolved prefix is a literal even if the symlink target includes a
    # glob character. Interpret only the configured suffix as a pattern.
    prefix = prefix.rstrip("/") + "/"
    pattern = glob_re(suffix)
    return any(d.startswith(prefix) and pattern.match(d[len(prefix):]) for d in folders)


def _match_profile(profiles: dict, cwd: Path | None, base: Path) -> str | None:
    """The profile whose `roots` glob matches cwd or a folder above it; the longest pattern wins.
    Two profiles tied for the longest match is a config error, not a guess."""
    try:
        cur = (cwd or Path.cwd()).resolve()
    except OSError:  # the working folder was deleted
        return None
    fold = str.lower if os.name == "nt" else str
    folders = [fold(d.as_posix()) for d in (cur, *cur.parents)]
    hits: dict[str, int] = {}
    for name, prof in profiles.items():
        for raw in _list(prof.get("roots"), f"[profiles.{name}] roots"):
            path = Path(os.path.abspath(_expand(raw, base)))  # absolute, no `..`, root kept
            pat = fold(path.as_posix())
            if not any(glob_re(pat).match(d) for d in folders) and not _matches_resolved_root(path, folders):
                continue
            # Preserve specificity of the configured pattern, not the target's spelling.
            hits[name] = max(hits.get(name, 0), len(pat))
    if not hits:
        return None
    best = max(hits.values())
    tied = sorted(n for n, n_len in hits.items() if n_len == best)
    if len(tied) > 1:
        raise ConfigError(f"profiles {', '.join(tied)} all match {cur} through `roots`; "
                          "make one pattern more specific or pass --profile")
    return tied[0]


def load_context(profile: str | None = None, path: str | None = None,
                 config: str | None = None, env=os.environ, cwd: Path | None = None) -> Context:
    if path and (profile or env.get("DIVAN_PROFILE")):
        raise ConfigError("--path cannot be combined with --profile or DIVAN_PROFILE")
    cache = Path(os.path.expanduser(env.get("DIVAN_CACHE", DEFAULT_CACHE)))
    cfg_path = Path(os.path.expanduser(config or env.get("DIVAN_CONFIG", DEFAULT_CONFIG)))
    data: dict = {}
    if cfg_path.is_file():
        try:
            data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{cfg_path}: {e}") from e
    deny = data.get("check", {}).get("denylist_file")
    denylist = _expand(deny, cfg_path.parent) if deny else None

    if path:
        root = Path(os.path.expanduser(path)).resolve()
        if not root.is_dir():
            raise ConfigError(f"--path {path}: not a directory")
        c = Corpus(root.name, root)
        name = c.cfg.name or root.name
        c.name = re.sub(r"[^\w.-]+", "-", name)
        _check_cache(cache, {c.name: c})
        return Context("(path)", {c.name: c}, c.name, cache, denylist, path_mode=True)

    if not data.get("corpora"):
        raise ConfigError(
            f"no corpora configured (looked for {cfg_path}); "
            "pass --path DIR to work on one repo directly")
    profiles = data.get("profiles", {})
    pname = profile or env.get("DIVAN_PROFILE")
    if not pname:
        pname = _match_profile(profiles, cwd, cfg_path.parent) or "default"
    if pname not in profiles:
        if pname != "default":
            raise ConfigError(f"profile '{pname}' not found in {cfg_path}")
        prof = {"corpora": list(data["corpora"]),
                "write": next(iter(data["corpora"])) if len(data["corpora"]) == 1 else None}
    else:
        prof = profiles[pname]
        _list(prof.get("roots"), f"[profiles.{pname}] roots")
    names = prof.get("corpora", [])
    unknown = [n for n in names if n not in data["corpora"]]
    if unknown:
        raise ConfigError(f"profile '{pname}' lists unknown corpora: {', '.join(unknown)}")
    write = prof.get("write")
    if write and write not in names:
        raise ConfigError(f"profile '{pname}': write corpus '{write}' is not in its corpora list")
    corpora = {}
    for n in names:  # only the profile's own roots are ever resolved or touched
        v = data["corpora"][n]
        if "path" not in v:
            raise ConfigError(f"{cfg_path}: corpus '{n}' needs a path")
        corpora[n] = Corpus(n, _expand(v["path"], cfg_path.parent).resolve(), v.get("remote"), v.get("branch"))
    _check_cache(cache, corpora)
    uvars = {str(k): str(v) for k, v in data.get("vars", {}).items()}
    return Context(pname, corpora, write, cache, denylist, vars=uvars)
