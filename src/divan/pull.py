"""divan pull: bring each corpus clone up to date with its remote, by fast-forward only, never losing local work.

A pull touches a clone only when all of these hold:
  - the clone is on the corpus's destination branch (as `land` picks it), with no merge or rebase in progress;
  - the remote is the corpus's configured `remote` (same check as `land`);
  - the local branch has no commits the remote lacks (otherwise: diverged, left to you);
  - every file the update changes is either unchanged locally, or already holds exactly the incoming
    bytes (a note you landed: `land` pushes it without committing it locally).
Anything else is skipped with a reason, recorded for `divan corpora` and the session note.
Git's own fast-forward still checks the working tree, so a file that changes during a pull is kept.

`maybe_start()` runs a pull in a detached background process at most once per PULL_EVERY,
so the hook and `divan find` never wait on the network.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import lock, privdir
from .config import ConfigError, Context, Corpus
from .join import checkout_env
from .exe import find
from .land import destination_branch, entry_at, git, git_cmd, hash_blob, head_branch, matches_configured, push_remote

PULL_EVERY = 3600          # seconds between automatic pulls
FETCH_TIMEOUT = 60         # seconds for one fetch or ls-remote (git has no https connect timeout)
# The background pull must outlive the hook that starts it, so it leaves its parent's session or console.
DETACHED = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
             | subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True})
IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG")


@dataclass
class Result:
    corpus: str
    status: str    # updated | current | skipped | failed | local (no remote) | busy (another pull holds the lock)
    message: str


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "divan" / "pull"


def _key(c: Corpus) -> str:
    return hashlib.sha256(str(c.root).encode()).hexdigest()[:16] + ".json"


def net_env(top: Path) -> dict:
    """No prompts and no password dialogs: a pull runs unattended, often with no terminal. Stored
    credentials (credential helpers, an ssh agent, unencrypted keys) still work. GIT_TERMINAL_PROMPT
    alone does not stop git from calling an askpass program, which can open a dialog."""
    false = find("false") or "/bin/false"
    e = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_ASKPASS=false,
             SSH_ASKPASS=false, SSH_ASKPASS_REQUIRE="never")
    has_ssh_cmd = git(top, "config", "--get", "core.sshCommand", check=False).stdout.strip()
    if not e.get("GIT_SSH_COMMAND") and not has_ssh_cmd:
        e["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o ConnectTimeout=15"
    return e


def _net(top: Path, *args) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([*git_cmd(), "-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=30",
                               "-C", str(top), *args], capture_output=True, text=True, errors="replace",
                              stdin=subprocess.DEVNULL, env=net_env(top), timeout=FETCH_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ConfigError(f"git {args[0]} timed out after {FETCH_TIMEOUT}s") from None


def _worktree_entry(top: Path, rel: str) -> tuple[str, str] | None | bool:
    """(mode, blob id) of the file on disk, None if absent, False if it is something else (dir, symlink)."""
    p = top / rel
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return None
    if not os.path.isfile(p) or os.path.islink(p):
        return False
    mode = "100755" if st.st_mode & 0o111 else "100644"
    return mode, hash_blob(top, p.read_bytes())


def _plan(top: Path, head: str, tip: str, env: dict) -> tuple[list[str], list[tuple[str, tuple[str, str] | None]]]:
    """Paths the update changes that are dirty locally: (blocking, adoptable). Adoptable ones already
    hold the incoming content, so staging them first lets the fast-forward through. `env` names the
    index to read (the private copy, see _fast_forward)."""
    changed = {p for p in git(top, "diff", "--name-only", "-z", "--no-renames", head, tip).stdout.split("\0") if p}
    if not changed:
        return [], []
    # One status of the whole tree (not a pathspec per changed file, which can exceed the argument limit).
    out = git(top, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames", env=env).stdout
    dirty = {rec[3:] for rec in out.split("\0") if len(rec) > 3} & changed
    blocking, adopt = [], []
    for rel in sorted(dirty):
        theirs = entry_at(top, tip, rel)
        # Adopt only if the file on disk already holds the incoming version and nothing else is
        # staged for it: the index has HEAD's version, or already the incoming one.
        if _worktree_entry(top, rel) == theirs and index_entry(top, rel, env) in (entry_at(top, head, rel), theirs):
            adopt.append((rel, theirs))
        else:
            blocking.append(rel)
    return blocking, adopt


def index_entry(top: Path, rel: str, env: dict) -> tuple[str, str] | None | bool:
    """(mode, blob id) staged for `rel`, None if not in the index, False if it is in conflict."""
    out = [x for x in git(top, "ls-files", "-s", "-z", "--", rel, env=env).stdout.split("\0") if x]
    if not out:
        return None
    meta, _ = out[0].split("\t", 1)
    mode, sha, stage = meta.split()
    return False if len(out) > 1 or stage != "0" else (mode, sha)


def _fast_forward(top: Path, gitdir: Path, branch: str, head: str, tip: str, res) -> Result:
    """Move `branch`, the working tree and the index from `head` to `tip` as one transaction.

    It holds git's own index lock (`index.lock`, created exclusively, the way git does) from the
    check to the end, so a git command you run meanwhile fails with "index.lock exists" instead
    of having its staging overwritten. All work happens on a private copy of the index; the real
    index is replaced only at the end, by renaming the lock file over it, as git commits an index.
    Until then nothing you staged is touched; if anything fails, the copy is thrown away."""
    index_lock, copy = gitdir / "index.lock", gitdir / f"divan-pull-index-{os.getpid()}"
    try:
        lfd = os.open(index_lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
    except FileExistsError:
        return res("skipped", "git is busy in this clone (index.lock exists); it will be retried")
    committed = False
    try:
        if (git(top, "rev-parse", "--verify", "-q", "HEAD", check=False).stdout.strip() != head
                or git(top, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() != branch):
            return res("skipped", "the branch moved during the pull; it will be retried")
        real = gitdir / "index"
        if real.exists():
            shutil.copyfile(real, copy)
        env = dict(checkout_env(os.environ), GIT_INDEX_FILE=str(copy))
        git(top, "update-index", "-q", "--refresh", env=env, check=False)
        blocking, adopt = _plan(top, head, tip, env)
        if blocking:
            shown = ", ".join(blocking[:3]) + (f" and {len(blocking) - 3} more" if len(blocking) > 3 else "")
            return res("skipped", f"local changes to {shown} differ from the incoming version; "
                                  "commit, land or discard them, then run divan pull")
        for rel, entry in adopt:   # these files already hold the incoming bytes (a landed note)
            if entry is None:
                git(top, "update-index", "--force-remove", "--", rel, env=env)
            else:
                git(top, "update-index", "--add", "--cacheinfo", f"{entry[0]},{entry[1]},{rel}", env=env)
        # Two-way merge, the same check git's own fast-forward makes: it refuses to overwrite any file
        # that differs from the index. No hooks, no global or system config (no filter a corpus could
        # select; see join.checkout_env).
        rt = git(top, "read-tree", "-m", "-u", head, tip, env=env, check=False)
        if rt.returncode != 0:
            raise ConfigError("fast-forward refused: " + (rt.stderr or rt.stdout).strip())
        # The new index is complete and on disk before the branch moves. If the branch update then
        # fails, the working tree already holds the incoming files and the next pull adopts them.
        data = copy.read_bytes()
        view = memoryview(data)
        while view:
            view = view[os.write(lfd, view):]
        os.fsync(lfd)
        if os.fstat(lfd).st_size != len(data):
            raise ConfigError("could not write the new index; nothing was changed")
        os.close(lfd)   # Windows cannot rename a file that is still open
        lfd = None
        git(top, "update-ref", "-m", "divan pull: fast-forward", f"refs/heads/{branch}", tip, head)
        try:
            os.replace(index_lock, real)   # on Windows, fails while another program holds the index open
        except OSError:
            # Never leave the branch ahead of the index: a commit would then undo the pull. Moved
            # back, the branch is where a failed update-ref leaves it, and the next pull adopts the files.
            git(top, "update-ref", "-m", "divan pull: undo", f"refs/heads/{branch}", head, tip, check=False)
            raise
        committed = True
    finally:
        if lfd is not None:
            os.close(lfd)
        if not committed:
            index_lock.unlink(missing_ok=True)
        copy.unlink(missing_ok=True)
    n = git(top, "rev-list", "--count", f"{head}..{tip}").stdout.strip()
    return res("updated", f"pulled {n} commit{'s' if n != '1' else ''}")


def _recorded(c: Corpus, r: Result) -> Result:
    record(c, r)
    return r


def pull_corpus(c: Corpus) -> Result:
    """Pull one corpus and record the result (a pull that finds another one running records nothing)."""
    def res(status, msg):
        return Result(c.name, status, msg)
    r = git(c.root, "rev-parse", "--show-toplevel", "--absolute-git-dir", check=False)
    if r.returncode != 0:
        return _recorded(c, res("local", "not a git clone"))
    top, gitdir = (Path(x) for x in r.stdout.splitlines()[:2])
    if not git(top, "remote").stdout.split():
        return _recorded(c, res("local", "no remote"))
    try:
        lockf = open(gitdir / "divan-pull.lock", "a")
    except OSError as e:
        return _recorded(c, res("failed", f"cannot open the pull lock: {e}"))
    try:
        try:
            if not lock.try_lock(lockf.fileno()):
                return res("busy", "another pull is running")
        except OSError as e:
            return _recorded(c, res("failed", f"cannot lock the pull lock: {e}"))
        try:
            r = _pull_locked(c, top, gitdir, res)
        except (ConfigError, subprocess.SubprocessError, OSError) as e:
            r = res("failed", str(e))
        record(c, r)   # under the lock, so an older pull cannot overwrite a newer result
        return r
    finally:
        lockf.close()


def _pull_locked(c: Corpus, top: Path, gitdir: Path, res) -> Result:
    branch = git(top, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if branch == "HEAD":
        return res("skipped", "detached HEAD")
    if any((gitdir / f).exists() for f in IN_PROGRESS):
        return res("skipped", "a merge, rebase or similar is in progress")
    remote = push_remote(top)
    url = git(top, "remote", "get-url", remote).stdout.strip()
    if c.remote:
        matches_configured(url, remote, c.remote)
    if c.branch:
        dbranch = destination_branch(top, url, c.branch)   # validates the configured name
    else:
        dbranch = head_branch(_net(top, "ls-remote", "--symref", "--", url, "HEAD").stdout, remote)
    if branch != dbranch:
        return res("skipped", f"on branch {branch}; only {dbranch} is pulled")
    tmp = f"refs/divan/pull-{os.getpid()}"
    for old in git(top, "for-each-ref", "--format=%(refname)", "refs/divan/").stdout.split():
        if old.startswith("refs/divan/pull-"):   # left by a pull that was killed; we hold the lock
            git(top, "update-ref", "-d", old, check=False)
    f = _net(top, "fetch", "-q", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
             "--", url, f"+refs/heads/{dbranch}:{tmp}")
    if f.returncode != 0:
        raise ConfigError(f"cannot fetch {remote}/{dbranch}: {f.stderr.strip()}")
    try:
        tip = git(top, "rev-parse", tmp).stdout.strip()
    finally:
        git(top, "update-ref", "-d", tmp, check=False)
    git(top, "update-ref", "-m", "divan pull", f"refs/remotes/{remote}/{dbranch}", tip, check=False)
    head = git(top, "rev-parse", "--verify", "-q", "HEAD", check=False).stdout.strip()
    if head == tip:
        return res("current", "up to date")
    if not head or git(top, "merge-base", "--is-ancestor", tip, head, check=False).returncode == 0:
        if not head:
            return res("skipped", "the local branch has no commits")
        return res("current", "up to date (your branch has commits the remote lacks)")
    if git(top, "merge-base", "--is-ancestor", head, tip, check=False).returncode != 0:
        return res("skipped", f"your branch and {remote}/{dbranch} have diverged; run git pull")
    return _fast_forward(top, gitdir, branch, head, tip, res)


# ---- recorded results -------------------------------------------------------

def record(c: Corpus, r: Result, now: float | None = None) -> None:
    fd = privdir.open_dir(state_dir(), create=True, forbidden_mode=0o022)
    if fd is None:
        return
    now = now or time.time()
    try:
        prev = _read_fd(fd, _key(c)) or {}
        data = {"corpus": c.name, "root": str(c.root), "attempt": now, "status": r.status, "message": r.message,
                "ok": now if r.status in ("updated", "current") else prev.get("ok")}
        tmp = f".{_key(c)}.{os.getpid()}"
        with os.fdopen(privdir.create_file(fd, tmp, excl=False), "w") as f:
            f.truncate(0)
            json.dump(data, f)
        privdir.replace(fd, tmp, _key(c))
    except OSError:
        pass
    finally:
        privdir.close_dir(fd)


def _read_fd(fd: int | Path, name: str) -> dict | None:
    try:
        with os.fdopen(privdir.open_file(fd, name)) as fh:
            d = json.loads(fh.read(65536))
        return d if isinstance(d, dict) and isinstance(d.get("message", ""), str) else None
    except (OSError, ValueError):
        return None


def last(c: Corpus) -> dict | None:
    fd = privdir.open_dir(state_dir(), create=False, forbidden_mode=0o022)
    if fd is None:
        return None
    try:
        d = _read_fd(fd, _key(c))
        return d if d and d.get("root") == str(c.root) else None
    finally:
        privdir.close_dir(fd)


def problems(ctx: Context) -> list[str]:
    """One line per corpus whose last automatic pull did not bring it up to date."""
    out = []
    for c in ctx.corpora.values():
        d = last(c)
        if d and d.get("status") in ("skipped", "failed"):
            out.append(f"{c.name}: not updated from its remote ({d['message'][:200]}).")
    return out


# ---- running ----------------------------------------------------------------

def pull(ctx: Context, names: list[str] | None = None) -> list[Result]:
    results = []
    for c in ctx.select(names):
        results.append(pull_corpus(c))
    return results


def maybe_start(ctx: Context, enabled: bool, now: float | None = None) -> bool:
    """Start a background `divan pull` if the last one started more than PULL_EVERY ago. Never waits."""
    if not enabled or ctx.path_mode or not ctx.corpora:
        return False
    fd = privdir.open_dir(state_dir(), create=True, forbidden_mode=0o022)
    if fd is None:
        return False
    now = now or time.time()
    stamp = None
    try:
        # The stamp's lock makes check-spawn-stamp one step: a second hook starting now sees it held.
        stamp = privdir.create_file(fd, "last-start", excl=False)
        if not lock.try_lock(stamp):
            return False
        st = os.fstat(stamp)
        if st.st_size and now - st.st_mtime < PULL_EVERY:   # an empty stamp was never confirmed
            return False
        args = [sys.executable, "-m", "divan", "pull", "--quiet", "--profile", ctx.profile]
        subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True, **DETACHED)
        os.ftruncate(stamp, 0)
        os.write(stamp, b"started\n")   # only after a successful spawn
        privdir.utime(fd, "last-start", now)
        return True
    except OSError:
        return False
    finally:
        if stamp is not None:
            os.close(stamp)
        privdir.close_dir(fd)
