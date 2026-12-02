"""divan land: commit exactly the named files, pull --rebase, push, retry on a race."""
import subprocess
import sys
import time
from pathlib import Path

from .check import check_corpus
from .config import ConfigError, Context, Corpus


def git(repo: Path, *args, check=True) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise ConfigError(f"git {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()}")
    return r


def corpus_of(ctx: Context, path: Path) -> tuple[Corpus, str]:
    for c in ctx.corpora.values():
        try:
            return c, path.resolve().relative_to(c.root).as_posix()
        except ValueError:
            continue
    raise ConfigError(f"{path} is not inside any corpus of profile '{ctx.profile}'")


def land(ctx: Context, files: list[str], message: str, retries: int = 4, log=print) -> list[str]:
    by_corpus: dict[str, tuple[Corpus, list[str]]] = {}
    for f in files:
        c, rel = corpus_of(ctx, Path(f).expanduser().absolute())
        by_corpus.setdefault(c.name, (c, []))[1].append(rel)
    shas = []
    for c, rels in by_corpus.values():
        if c.cfg.shared:
            findings, _ = check_corpus(ctx, c, rels)
            errs = [f for f in findings if f.severity == "error"]
            if errs:
                for f in errs:
                    log(f"{c.name}:{f.path}:{f.line}: {f.rule}: {f.message}")
                raise ConfigError(f"refusing to land in shared corpus '{c.name}': divan check has errors")
        top = Path(git(c.root, "rev-parse", "--show-toplevel").stdout.strip())
        paths = [str((c.root / r).resolve().relative_to(top)) for r in rels]
        if not git(top, "status", "--porcelain", "--", *paths).stdout.strip():
            log(f"{c.name}: nothing to land (files unchanged)")
            continue
        git(top, "add", "-A", "--", *paths)
        # --only commits just these paths, whatever else is staged in the index
        git(top, "commit", "-q", "-m", message, "--only", "--", *paths)
        sha = git(top, "rev-parse", "HEAD").stdout.strip()
        branch = git(top, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if git(top, "remote", check=False).stdout.split() == []:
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
