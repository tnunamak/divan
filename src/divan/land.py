"""divan land: commit exactly the named files, pull --rebase, push, retry on a race."""
import os
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from .check import check_corpus
from .config import ConfigError, Context, Corpus
from .safe import contain, is_inside


def git(repo: Path, *args, check=True, env=None, input=None) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "--literal-pathspecs", "-C", str(repo), *args], capture_output=True,
                       env=env, input=input)
    r.stdout, r.stderr = r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
    if check and r.returncode != 0:
        raise ConfigError(f"git {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()}")
    return r


def corpus_of(ctx: Context, path: Path) -> tuple[Corpus, str]:
    for c in ctx.corpora.values():
        if is_inside(c.root, path):
            return c, os.path.relpath(os.path.realpath(path), c.root)
    raise ConfigError(f"{path} is not inside any corpus of profile '{ctx.profile}'")


def literal_file(path: Path) -> None:
    """Only existing regular files (not symlinks, directories or globs) can be landed."""
    try:
        st = os.lstat(path)
    except OSError:
        raise ConfigError(f"{path}: no such file (land takes literal paths, not globs)") from None
    if not stat.S_ISREG(st.st_mode):
        raise ConfigError(f"{path}: not a regular file (no directories, globs or symlinks)")


def commit_blobs(top: Path, blobs: dict[str, tuple[bytes, str]], message: str) -> str | None:
    """Commit exactly these (path -> bytes, mode) on HEAD without touching the working
    tree or other staged changes. Returns the new commit, or None if nothing changed."""
    gitdir = Path(git(top, "rev-parse", "--absolute-git-dir").stdout.strip())
    head = git(top, "rev-parse", "--verify", "-q", "HEAD", check=False)
    head_sha = head.stdout.strip() if head.returncode == 0 else None
    with tempfile.TemporaryDirectory(dir=gitdir) as td:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(td, "index"))
        if head_sha:
            git(top, "read-tree", head_sha, env=env)
        for rel, (data, mode) in blobs.items():
            sha = subprocess.run(["git", "-C", str(top), "hash-object", "-w", "--stdin"], input=data,
                                 capture_output=True, check=True).stdout.decode().strip()
            git(top, "update-index", "--add", "--cacheinfo", f"{mode},{sha},{rel}", env=env)
        tree = git(top, "write-tree", env=env).stdout.strip()
    if head_sha and tree == git(top, "rev-parse", f"{head_sha}^{{tree}}").stdout.strip():
        return None
    args = ["commit-tree", tree, "-m", message] + (["-p", head_sha] if head_sha else [])
    new = git(top, *args).stdout.strip()
    git(top, "update-ref", "-m", "divan land", "HEAD", new, head_sha or "")
    git(top, "reset", "-q", "--", *blobs, check=False)  # sync the index entries for these paths
    return new


def land(ctx: Context, files: list[str], message: str, retries: int = 4, log=print) -> list[str]:
    by_corpus: dict[str, tuple[Corpus, list[str]]] = {}
    for f in files:
        p = Path(f).expanduser().absolute()
        literal_file(p)
        c, rel = corpus_of(ctx, p)
        by_corpus.setdefault(c.name, (c, []))[1].append(rel)
    shas = []
    for c, rels in by_corpus.values():
        data = {r: contain(c.root, c.root / r, "file").read_bytes() for r in rels}  # inspected == committed
        if c.cfg.shared:
            findings, _ = check_corpus(ctx, c, rels, read=lambda r: data[r])
            errs = [f for f in findings if f.severity == "error"]
            if errs:
                for f in errs:
                    log(f"{c.name}:{f.path}:{f.line}: {f.rule}: {f.message}")
                raise ConfigError(f"refusing to land in shared corpus '{c.name}': divan check has errors")
        top = Path(git(c.root, "rev-parse", "--show-toplevel").stdout.strip())
        has_remote = bool(git(top, "remote").stdout.split())
        if has_remote and git(top, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0:
            ahead = git(top, "rev-list", "--count", "HEAD", "--not", "--remotes").stdout.strip()
            if ahead != "0":
                raise ConfigError(f"{c.name}: the branch has {ahead} unpushed commit(s) besides this one; "
                                  "push or reset them first, so land publishes only your files")
        blobs = {}
        for r in rels:
            rel_top = os.path.relpath(os.path.realpath(c.root / r), os.path.realpath(top))
            mode = "100755" if os.access(c.root / r, os.X_OK) else "100644"
            blobs[rel_top] = (data[r], mode)
        sha = commit_blobs(top, blobs, message)
        if sha is None:
            log(f"{c.name}: nothing to land (files unchanged)")
            continue
        branch = git(top, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if not has_remote:
            log(f"{c.name}: committed {sha[:10]} (no remote, not pushed)")
            shas.append(sha)
            continue
        last = ""
        for attempt in range(retries + 1):
            if git(top, "ls-remote", "--exit-code", "--heads", "origin", branch, check=False).returncode == 0:
                pr = git(top, "pull", "--rebase", "--autostash", "origin", branch, check=False)
                if pr.returncode != 0:
                    last = pr.stderr.strip()
                    git(top, "rebase", "--abort", check=False)
                    time.sleep(0.3 * (attempt + 1))
                    continue
            ps = git(top, "push", "-u", "origin", f"HEAD:{branch}", check=False)
            if ps.returncode == 0:
                break
            last = ps.stderr.strip()
            time.sleep(0.3 * (attempt + 1))
        else:
            raise ConfigError(f"{c.name}: committed locally but push failed after {retries + 1} tries: {last}")
        sha = git(top, "rev-parse", "HEAD").stdout.strip()
        log(f"{c.name}: landed {sha[:10]} on {branch}")
        shas.append(sha)
    return shas
