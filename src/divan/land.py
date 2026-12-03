"""divan land: build one commit with exactly the named files on the fetched destination tip, push only that commit, retry on a race."""
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path

from .check import check_corpus
from .config import ConfigError, Context, Corpus
from .exe import git_exe
from .safe import contain, is_inside


def git_cmd() -> list[str]:
    # Every git process divan starts for a corpus runs with repo hooks off (no pre-push, no reference-transaction ...).
    return [git_exe(), "-c", "core.hooksPath=/dev/null"]


def git(repo: Path, *args, check=True, env=None, input=None) -> subprocess.CompletedProcess:
    r = subprocess.run([*git_cmd(), "--literal-pathspecs", "-C", str(repo), *args], capture_output=True,
                       env=env, input=input)
    r.stdout, r.stderr = r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
    if check and r.returncode != 0:
        raise ConfigError(f"git {' '.join(args[:2])} failed: {(r.stderr or r.stdout).strip()}")
    return r


def corpus_of(ctx: Context, path: Path) -> tuple[Corpus, str]:
    for c in ctx.corpora.values():
        if is_inside(c.root, path):
            return c, Path(os.path.realpath(path)).relative_to(c.root).as_posix()
    raise ConfigError(f"{path} is not inside any corpus of profile '{ctx.profile}'")


def literal_file(path: Path) -> None:
    """Only existing regular files (not symlinks, directories or globs) can be landed."""
    try:
        st = os.lstat(path)
    except OSError:
        raise ConfigError(f"{path}: no such file (land takes literal paths, not globs)") from None
    if not stat.S_ISREG(st.st_mode):
        raise ConfigError(f"{path}: not a regular file (no directories, globs or symlinks)")


def build_commit(top: Path, parent: str | None, blobs: dict[str, tuple[bytes, str]], message: str) -> str | None:
    """A commit on `parent` that changes only these (path -> bytes, mode). Touches neither the
    working tree, the index nor any ref. Returns None if it would change nothing."""
    gitdir = Path(git(top, "rev-parse", "--absolute-git-dir").stdout.strip())
    with tempfile.TemporaryDirectory(dir=gitdir) as td:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(td, "index"))
        if parent:
            git(top, "read-tree", parent, env=env)
        for rel, (data, mode) in blobs.items():
            sha = subprocess.run([*git_cmd(), "-C", str(top), "hash-object", "-w", "--stdin"], input=data,
                                 capture_output=True, check=True).stdout.decode().strip()
            git(top, "update-index", "--add", "--cacheinfo", f"{mode},{sha},{rel}", env=env)
        tree = git(top, "write-tree", env=env).stdout.strip()
    if parent and tree == git(top, "rev-parse", f"{parent}^{{tree}}").stdout.strip():
        return None
    return git(top, "commit-tree", tree, "-m", message, *(["-p", parent] if parent else [])).stdout.strip()


BRANCH_OK = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._/-]*")


def default_branch(top: Path, remote: str) -> str:
    """The branch the remote's HEAD points at, read from the remote itself. `remote` is the
    validated URL (see one_destination), not a remote name."""
    return head_branch(git(top, "ls-remote", "--symref", "--", remote, "HEAD", check=False).stdout, remote)


def head_branch(ls_remote_out: str, remote: str) -> str:
    """The branch in `git ls-remote --symref <url> HEAD` output."""
    for line in ls_remote_out.splitlines():
        if line.startswith("ref:"):
            ref = line.split()[1]
            if ref.startswith("refs/heads/") and BRANCH_OK.fullmatch(ref[len("refs/heads/"):]):
                return ref[len("refs/heads/"):]
    raise ConfigError(f"cannot tell the default branch of remote '{remote}'; "
                      "set `branch` for this corpus in your config")


def push_remote(top: Path) -> str:
    """The remote a landing goes to: origin, else the only remote. No network."""
    remotes = git(top, "remote").stdout.split()
    remote = "origin" if "origin" in remotes else (remotes[0] if len(remotes) == 1 else "")
    if remote not in remotes:
        raise ConfigError("cannot tell which remote to push to; name it origin")
    return remote


def destination_branch(top: Path, remote: str, branch: str | None = None) -> str:
    """The branch a landing is pushed to: the corpus config's `branch`, else the remote's
    default branch (this contacts the remote). The local upstream setting never picks it."""
    if branch:
        if not BRANCH_OK.fullmatch(branch):
            raise ConfigError(f"invalid `branch` '{branch}' in the corpus config")
        return branch
    return default_branch(top, remote)


def fetch_tip(top: Path, remote: str, branch: str) -> str:
    tmp = f"refs/divan/tmp-{os.getpid()}"
    r = git(top, "fetch", "-q", "--", remote, f"+refs/heads/{branch}:{tmp}", check=False)
    if r.returncode != 0:
        raise ConfigError(f"cannot fetch {remote}/{branch}: {r.stderr.strip()}")
    try:
        return git(top, "rev-parse", tmp).stdout.strip()
    finally:
        git(top, "update-ref", "-d", tmp, check=False)


def hash_blob(top: Path, data: bytes) -> str:
    return subprocess.run([*git_cmd(), "-C", str(top), "hash-object", "--stdin"], input=data,
                          capture_output=True, check=True).stdout.decode().strip()


def entry_at(top: Path, rev: str | None, path: str) -> tuple[str, str] | None:
    """(mode, object id) of `path` in `rev`, or None if absent. Mode counts: a chmod is a change."""
    if not rev:
        return None
    out = git(top, "ls-tree", "-z", rev, "--", path).stdout.split("\0")[0]
    if not out:
        return None
    mode, _type, sha = out.split("\t", 1)[0].split()
    return mode, sha


def one_destination(top: Path, remote: str) -> str:
    """A push must have exactly one receiver, and it must be the place we fetched from.
    Returns that URL: land then talks to this literal URL, never to the remote's name again, so a
    later change to the remote's settings cannot redirect a retry. (URLs are not printed: they can
    carry credentials.)"""
    fetch = git(top, "remote", "get-url", remote).stdout.strip()
    pushes = git(top, "remote", "get-url", "--push", "--all", remote).stdout.splitlines()
    if len(pushes) != 1:
        raise ConfigError(f"remote '{remote}' has more than one push URL; "
                          "land needs one destination for fetch and push")
    if pushes[0] != fetch:
        raise ConfigError(f"remote '{remote}': its fetch and push destinations differ; "
                          "land needs one destination for fetch and push")
    return pushes[0]


DEFAULT_PORTS = {"ssh": "22", "https": "443", "http": "80", "git": "9418"}
# Hosts where the ssh and https addresses of a repository are known to reach the same repository.
# Anywhere else (a self-hosted server) they can be two different services, so they do not match.
SAME_REPO_HOSTS = {"github.com", "gitlab.com", "bitbucket.org", "codeberg.org"}


def normalize_url(u: str) -> str:
    """Identity of a git address, used to compare the configured remote with the actual one.

    Known hosts (SAME_REPO_HOSTS): transport, host, port and path; the login user does not count
    and ssh, scp-style and https on default ports are one repository.
    Any other host: the address must be equal as a string after only three changes: the host is
    lower-cased, trailing slashes are dropped, and an explicit default port is dropped. A trailing
    .git is kept there: `notes` and `notes.git` can be two different repositories. So scp-style (a path relative to the login's home) and ssh:// (an absolute path) differ,
    and so do different users, transports and paths."""
    u = u.strip()
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://(?:([^@/]*)@)?([^/:]+)(?::(\d+))?/(.*)$", u)
    if m:
        scheme, user, host, port, path = m.groups()
        scheme, style = scheme.lower(), "url"
    else:
        m = re.match(r"^(?:([^@/]*)@)?([^/:]+):(.*)$", u)  # scp-style [user@]host:path (ssh, port 22)
        if not m:
            return u.rstrip("/")
        user, host, path = m.groups()
        scheme, port, style = "ssh", None, "scp"
    host = host.lower()
    path = path.strip("/") if style == "url" else path.rstrip("/")
    default = not port or port == DEFAULT_PORTS.get(scheme)
    if host in SAME_REPO_HOSTS and scheme in ("ssh", "https"):
        path = path.removesuffix(".git")
        where = host if default else f"{host}:{port}"
        return f"{'web' if default else scheme}://{where}/{path.strip('/')}"
    who = f"{user}@" if user is not None else ""
    where = host if default else f"{host}:{port}"
    if style == "scp":
        return f"scp:{who}{where}:{path}"
    return f"{scheme}://{who}{where}/{path}"


def matches_configured(url: str, remote: str, configured: str) -> None:
    """The corpus config says where this corpus lives; the git remote is mutable
    (an upstream setting, a checkout's .git/config). Refuse a push elsewhere."""
    if normalize_url(url) != normalize_url(configured):
        raise ConfigError(f"remote '{remote}' does not point at this corpus's configured "
                          "remote (divan.toml `remote`); refusing to push")


def _before_push(top: Path, candidate: str) -> None:
    """Seam between building the candidate and pushing it (tests use it to race)."""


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
        blobs = {}
        for r in rels:
            rel_top = Path(os.path.realpath(c.root / r)).relative_to(os.path.realpath(top)).as_posix()
            mode = "100755" if (os.name != "nt" and os.access(c.root / r, os.X_OK)) else "100644"
            blobs[rel_top] = (data[r], mode)
        own = list(blobs)
        head = git(top, "rev-parse", "--verify", "-q", "HEAD", check=False).stdout.strip() or None
        branch = git(top, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if not git(top, "remote").stdout.split():
            cand = build_commit(top, head, blobs, message)
            if cand is None:
                log(f"{c.name}: nothing to land (files unchanged)")
                continue
            git(top, "update-ref", "-m", "divan land", "HEAD", cand, head or "")
            git(top, "reset", "-q", "--", *own, check=False)
            log(f"{c.name}: committed {cand[:10]} (no remote, not pushed)")
            shas.append(cand)
            continue
        if branch == "HEAD":
            raise ConfigError(f"{c.name}: detached HEAD; check out a branch first")
        remote = push_remote(top)
        url = one_destination(top, remote)     # both URL checks come before any contact with the remote
        if c.remote:
            matches_configured(url, remote, c.remote)
        dbranch = destination_branch(top, url, c.branch)   # from here on: the validated URL, not the name
        last, base = "", None
        for attempt in range(retries + 1):
            tip = fetch_tip(top, url, dbranch)
            if attempt == 0:  # the commit your copy of each note was based on
                mb = git(top, "merge-base", head, tip, check=False) if head else None
                base = mb.stdout.strip() if mb is not None and mb.returncode == 0 else None
            for rel_top, (blob, mode) in blobs.items():
                theirs = entry_at(top, tip, rel_top)
                if theirs != entry_at(top, base, rel_top) and theirs != (mode, hash_blob(top, blob)):
                    raise ConfigError(
                        f"{c.name}: conflict on {rel_top}: it changed on {remote}/{dbranch} after your copy "
                        "was made. Run git pull and redo your change on top of it; nothing was pushed")
            # the candidate sits on the destination tip: only your checked files differ from it
            cand = build_commit(top, tip, blobs, message)
            if cand is None:
                log(f"{c.name}: nothing to land (files unchanged)")
                break
            if git(top, "rev-list", "--count", f"{tip}..{cand}").stdout.strip() != "1":
                raise ConfigError(f"{c.name}: internal error: outgoing range is not exactly one commit")
            _before_push(top, cand)
            # this SHA, never HEAD; the lease makes the receiver check its tip is still `tip` at send time.
            # No tags or submodules ride along, whatever push.followTags or push.recurseSubmodules say.
            ps = git(top, "push", "--no-follow-tags", "--recurse-submodules=no",
                     f"--force-with-lease=refs/heads/{dbranch}:{tip}", "--", url,
                     f"{cand}:refs/heads/{dbranch}", check=False)
            if ps.returncode == 0:
                log(f"{c.name}: landed {cand} on {remote}/{dbranch}. Your local files were not touched; "
                    "divan pull (or the next automatic pull) brings the local branch up to date")
                shas.append(cand)
                break
            last = ps.stderr.strip()
            time.sleep(0.3 * (attempt + 1))
        else:
            raise ConfigError(f"{c.name}: push failed after {retries + 1} tries: {last}")
    return shas
