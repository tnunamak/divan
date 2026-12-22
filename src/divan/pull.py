"""divan pull: bring each corpus clone up to date with its remote, by fast-forward only, never losing local work.

A pull touches a clone only when all of these hold:
  - the clone is on the corpus's destination branch (as `land` picks it), with no merge or rebase in progress;
  - the remote is the corpus's configured `remote` (same check as `land`);
  - the local branch has no commits the remote lacks (otherwise: diverged, left to you);
  - every file the update changes is either unchanged locally, or already holds exactly the incoming
    Git blob after built-in clean conversion (as with a note landed without a local commit).
An interrupted pull leaves a journal so the original transition can be safely finished before any newer one.
Anything else is skipped with a reason, recorded for `divan corpora` and the session note.
Git's own fast-forward still checks the working tree, so a file that changes during a pull is kept.

`maybe_start()` runs a pull in a detached background process at most once per PULL_EVERY,
so the hook and `divan find` never wait on the network.
"""
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from . import lock, privdir
from .config import ConfigError, Context, Corpus
from .join import checkout_env
from .exe import find_git_tool
from .land import destination_branch, entry_at, git, git_cmd, hash_blob, head_branch, matches_configured, push_remote

PULL_EVERY = 3600          # seconds between automatic pulls
FETCH_TIMEOUT = 60         # seconds for one fetch or ls-remote (git has no https connect timeout)
# The background pull must outlive the hook that starts it, so it leaves its parent's session or console.
DETACHED = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
             | subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True})
IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG")
RECOVERY = "divan-pull-recovery.json"
OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
BUSY_INDEX = "git is busy in this clone (index.lock exists); it will be retried"
INTERRUPTED_INDEX = ("an interrupted divan pull may have left index.lock. Wait for any active git command; "
                     "remove index.lock only after confirming it is stale, then run divan pull again")
STAGED_ENTRY = re.compile(r"[0-7]{6} (?:[a-f0-9]{40}|[a-f0-9]{64}) [0-3]")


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


def _git_shell_arg(path: str) -> str:
    # Git for Windows parses these command strings with its POSIX shell, not cmd.exe.
    return shlex.quote(path.replace("\\", "/") if os.name == "nt" else path)


def _no_prompt_command() -> str:
    # A Git distribution need not ship false. Python is the trusted executable that started divan.
    return f"{_git_shell_arg(sys.executable)} -I -S -c {shlex.quote('raise SystemExit(1)')}"


def net_env(top: Path) -> dict:
    """No prompts and no password dialogs: a pull runs unattended, often with no terminal. Stored
    credentials (credential helpers, an ssh agent, unencrypted keys) still work. GIT_TERMINAL_PROMPT
    alone does not stop git from calling an askpass program, which can open a dialog."""
    false = find_git_tool("false")
    e = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never",
             GIT_ASKPASS=_git_shell_arg(false) if false else _no_prompt_command(),
             SSH_ASKPASS_REQUIRE="never")
    # OpenSSH wants an executable path here, not a shell command. If no false exists, drop any
    # inherited askpass and rely on its explicit never setting and our default BatchMode.
    if false:
        e["SSH_ASKPASS"] = false
    else:
        e.pop("SSH_ASKPASS", None)
    has_ssh_cmd = git(top, "config", "--get", "core.sshCommand", check=False).stdout.strip()
    if not e.get("GIT_SSH_COMMAND") and not has_ssh_cmd:
        ssh = find_git_tool("ssh")
        e["GIT_SSH_COMMAND"] = (f"{_git_shell_arg(ssh)} -o BatchMode=yes -o ConnectTimeout=15"
                                if ssh else _no_prompt_command())
    return e

def _net(top: Path, *args) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([*git_cmd(), "-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=30",
                               "-C", str(top), *args], capture_output=True, text=True, errors="replace",
                              stdin=subprocess.DEVNULL, env=net_env(top), timeout=FETCH_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ConfigError(f"git {args[0]} timed out after {FETCH_TIMEOUT}s") from None


def _eol_env(top: Path, git_env: dict) -> dict:
    """Carry only Git's built-in line-ending preferences into the protected checkout."""
    env = dict(git_env)
    env.pop("GIT_CONFIG_PARAMETERS", None)
    settings = []
    for key, allowed in (
        ("core.autocrlf", {"true", "false", "input"}),
        ("core.eol", {"lf", "crlf", "native"}),
    ):
        value = git(top, "config", "--type=bool-or-str", "--get", key, check=False).stdout.strip().lower()
        if value in allowed:
            settings.append((key, value))
    env["GIT_CONFIG_COUNT"] = str(len(settings))
    for i, (key, value) in enumerate(settings):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = value
    return env


_CLEAN_ATTRIBUTES = ("filter", "text", "crlf", "eol", "ident", "working-tree-encoding")


def _attributes(top: Path, rel: str, env: dict, extra: tuple[str, ...] = ()) -> tuple[str, ...] | None:
    out = git(top, *extra, "check-attr", "-z", *_CLEAN_ATTRIBUTES, "--", rel, env=env, check=False)
    fields = out.stdout.split("\0")
    if out.returncode != 0 or fields[1:-1:3] != list(_CLEAN_ATTRIBUTES):
        return None
    return tuple(fields[2:-1:3])


def _builtin_clean_blob(top: Path, rel: str, data: bytes, env: dict) -> str | None:
    """Ask Git to clean these bytes without loading any external filter commands.

    Filters in a corpus's local Git config are not removed by checkout_env.
    Use separate, empty Git metadata, keeping the worktree and read-only access
    to its private index and objects (Git's text=auto also consults the index).
    A custom driver or a difference in attribute resolution is not evidence
    for adopting a file; compare its raw bytes instead.
    """
    expected = _attributes(top, rel, env)
    if expected is None or expected[0] not in ("unspecified", "unset"):
        return None
    object_dir = git(top, "rev-parse", "--git-path", "objects").stdout.strip()
    object_format = git(top, "rev-parse", "--show-object-format", check=False).stdout.strip()
    safe_config_keys = {"GIT_CONFIG_COUNT"}
    for i in range(int(env.get("GIT_CONFIG_COUNT", "0"))):
        safe_config_keys.update((f"GIT_CONFIG_KEY_{i}", f"GIT_CONFIG_VALUE_{i}"))
    clean_env = checkout_env({k: v for k, v in env.items() if not k.startswith("GIT_")})
    clean_env.update({k: env[k] for k in safe_config_keys if k in env})
    with tempfile.TemporaryDirectory(prefix="divan-clean-") as work:
        scratch = Path(work) / "git"
        hash_format = ("--object-format=sha256",) if object_format == "sha256" else ()
        initialized = git(Path(work), "init", "-q", "--bare", "--template=", *hash_format, str(scratch),
                          env=clean_env, check=False)
        if initialized.returncode != 0:
            return None
        clean_env["GIT_OBJECT_DIRECTORY"] = str((top / object_dir).resolve())
        clean_env["GIT_INDEX_FILE"] = env["GIT_INDEX_FILE"]
        isolated = (f"--git-dir={scratch}", f"--work-tree={top}")
        if _attributes(top, rel, clean_env, isolated) != expected:
            return None
        clean = git(top, *isolated, "hash-object", f"--path={rel}", "--stdin", input=data, env=clean_env,
                    check=False)
        return clean.stdout.strip() if clean.returncode == 0 else None


def _worktree_entry(top: Path, rel: str, env: dict, normalize_to: tuple[str, str] | None) -> tuple[str, str] | None | bool:
    """(mode, blob id) of the file on disk, None if absent, False if it is not a regular file."""
    p = top / rel
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return False
    mode = "100755" if st.st_mode & 0o111 else "100644"
    data = p.read_bytes()
    raw = hash_blob(top, data)
    if normalize_to and mode == normalize_to[0] and raw != normalize_to[1]:
        clean = _builtin_clean_blob(top, rel, data, env)
        if clean is not None:
            return mode, clean
    return mode, raw

def _plan(top: Path, head: str, tip: str, env: dict, *,
          changed: set[str] | None = None) -> tuple[list[str], list[tuple[str, tuple[str, str] | None]]]:
    """Paths the update changes that are dirty locally: (blocking, adoptable). Adoptable ones already
    hold the incoming content, so staging them first lets the fast-forward through. `env` names the
    index to read (the private copy, see _fast_forward)."""
    if changed is None:
        changed = _changed_paths(top, head, tip)
    if not changed:
        return [], []
    # One status of the whole tree (not a pathspec per changed file, which can exceed the argument limit).
    out = git(top, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames", env=env).stdout
    dirty = {rec[3:] for rec in out.split("\0") if len(rec) > 3} & changed
    blocking, adopt = [], []
    for rel in sorted(dirty):
        theirs = entry_at(top, tip, rel)
        # Adopt only if the file already holds the incoming version and no other version is staged.
        # Do not infer equivalence from current attributes if the incoming update changes those attributes.
        attrs_changing = any((parent / ".gitattributes").as_posix() in changed for parent in PurePosixPath(rel).parents)
        if (index_entry(top, rel, env) in (entry_at(top, head, rel), theirs)
                and _worktree_entry(top, rel, env, None if attrs_changing else theirs) == theirs):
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


@dataclass(frozen=True)
class _Recovery:
    branch: str
    head: str
    tip: str
    index_entries: dict[str, tuple[str, ...]] | None
    index_hash: str | None = None  # Older interrupted pulls recorded the whole index.


def _read_recovery(path: Path) -> _Recovery | None:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        value = json.loads(data)
        common = {"branch", "head", "tip"}
        if not isinstance(value, dict) or set(value) not in (common | {"index_hash"}, common | {"index_entries"}):
            raise ValueError
        branch, head, tip = (value[k] for k in ("branch", "head", "tip"))
        if (not isinstance(branch, str) or not branch
                or any(not isinstance(oid, str) or not OID.fullmatch(oid) for oid in (head, tip)) or head == tip):
            raise ValueError
        if "index_hash" in value:
            legacy = value["index_hash"]
            if legacy is not None and (not isinstance(legacy, str) or not re.fullmatch(r"[a-f0-9]{64}", legacy)):
                raise ValueError
            return _Recovery(branch, head, tip, None, legacy)
        entries = value["index_entries"]
        if not isinstance(entries, dict) or any(
            not path or "\0" in path or not isinstance(rows, list) or not rows
            or any(not isinstance(row, str) or not STAGED_ENTRY.fullmatch(row) for row in rows)
            for path, rows in entries.items()
        ):
            raise ValueError
        return _Recovery(branch, head, tip, {path: tuple(rows) for path, rows in entries.items()})
    except ValueError:
        raise ConfigError(f"cannot read {RECOVERY}; no recovery was attempted. Inspect git status before removing it") from None


def _write_recovery(path: Path, branch: str, head: str, tip: str,
                    index_entries: dict[str, tuple[str, ...]]) -> None:
    # A killed process must leave the old complete journal or the new complete journal, never half of one.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=path.name + ".", delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump({"branch": branch, "head": head, "tip": tip, "index_entries": index_entries}, stream)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()  # Windows cannot rename an open file
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _index_hash(index: Path) -> str | None:
    try:
        return hashlib.sha256(index.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def _changed_paths(top: Path, head: str, tip: str) -> set[str]:
    return {p for p in git(top, "diff", "--name-only", "-z", "--no-renames", head, tip).stdout.split("\0") if p}


def _staged_entries(top: Path, paths: set[str], env: dict) -> dict[str, tuple[str, ...]]:
    """The mode, blob and conflict stage for each present path; ignore index caching metadata."""
    if not paths:
        return {}
    entries: dict[str, list[str]] = {}
    # One literal path comparison per row; do not put a potentially long or magic pathspec on argv.
    for record in git(top, "ls-files", "--stage", "-z", env=env).stdout.split("\0"):
        if record:
            meta, path = record.split("\t", 1)
            if path in paths:
                entries.setdefault(path, []).append(meta)
    return {path: tuple(rows) for path, rows in entries.items()}


def _on_branch(top: Path, branch: str, head: str) -> bool:
    return (git(top, "rev-parse", "--verify", "-q", "HEAD", check=False).stdout.strip() == head
            and git(top, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == branch)


class _IndexBusy(Exception):
    pass


@dataclass
class _IndexTransaction:
    real: Path
    copy: Path
    lockfile: Path
    stream: BinaryIO
    env: dict
    committed: bool = False

    def prepare(self) -> None:
        # Finish all the disk writes before moving HEAD. The lock remains in place for other git users.
        data = self.copy.read_bytes()
        self.stream.write(data)
        self.stream.flush()
        os.fsync(self.stream.fileno())
        if os.fstat(self.stream.fileno()).st_size != len(data):
            raise ConfigError("could not write the replacement index")
        self.stream.close()  # Windows cannot rename an open file

    def commit(self) -> None:
        os.replace(self.lockfile, self.real)
        self.committed = True


@contextmanager
def _index_transaction(gitdir: Path):
    # The real index is replaced only by renaming git's exclusive lock over it. All edits use a private copy.
    lockfile, copy = gitdir / "index.lock", gitdir / f"divan-pull-index-{os.getpid()}"
    try:
        fd = os.open(lockfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
    except FileExistsError:
        raise _IndexBusy from None
    stream = os.fdopen(fd, "wb")
    real = gitdir / "index"
    tx = _IndexTransaction(real, copy, lockfile, stream, dict(checkout_env(os.environ), GIT_INDEX_FILE=str(copy)))
    try:
        if real.exists():
            shutil.copyfile(real, copy)
        yield tx
    finally:
        stream.close()
        if not tx.committed:
            lockfile.unlink(missing_ok=True)
        copy.unlink(missing_ok=True)


def _path_summary(paths) -> str:
    paths = sorted(paths)
    return ", ".join(paths[:3]) + (f" and {len(paths) - 3} more" if len(paths) > 3 else "")


def _fast_forward(top: Path, gitdir: Path, branch: str, head: str, tip: str, res) -> Result:
    """Move branch, checkout and index, with a journal to recover either interruption window."""
    marker = gitdir / RECOVERY
    try:
        with _index_transaction(gitdir) as tx:
            if not _on_branch(top, branch, head):
                return res("skipped", "the branch moved during the pull; it will be retried")
            tx.env = _eol_env(top, tx.env)
            git(top, "update-index", "-q", "--refresh", env=tx.env, check=False)
            paths = _changed_paths(top, head, tip)
            blocking, adopt = _plan(top, head, tip, tx.env, changed=paths)
            if blocking:
                return res("skipped", f"local changes to {_path_summary(blocking)} differ from the incoming version; "
                                      "commit, land or discard them, then run divan pull")
            starting_entries = _staged_entries(top, paths, tx.env)
            for rel, entry in adopt:   # these files already hold the incoming bytes (a landed note)
                if entry is None:
                    git(top, "update-index", "--force-remove", "--", rel, env=tx.env)
                else:
                    git(top, "update-index", "--add", "--cacheinfo", f"{entry[0]},{entry[1]},{rel}", env=tx.env)
            _write_recovery(marker, branch, head, tip, starting_entries)
            # The same checkout safety check git's fast-forward makes. No hooks or global/system filters.
            rt = git(top, "read-tree", "-m", "-u", head, tip, env=tx.env, check=False)
            if rt.returncode != 0:
                raise ConfigError("fast-forward refused: " + (rt.stderr or rt.stdout).strip())
            tx.prepare()
            git(top, "update-ref", "-m", "divan pull: fast-forward", f"refs/heads/{branch}", tip, head)
            try:
                tx.commit()
            except OSError:
                # If possible put the branch back. If not, leave the journal for index-only recovery.
                git(top, "update-ref", "-m", "divan pull: undo", f"refs/heads/{branch}", head, tip, check=False)
                raise
            marker.unlink(missing_ok=True)
    except _IndexBusy:
        return res("skipped", INTERRUPTED_INDEX if marker.exists() else BUSY_INDEX)
    n = git(top, "rev-list", "--count", f"{head}..{tip}").stdout.strip()
    return res("updated", f"pulled {n} commit{'s' if n != '1' else ''}")


def _recover_index(top: Path, gitdir: Path, pending: _Recovery, res) -> Result | None:
    """HEAD reached the journal's tip: repair only the index, without touching worktree bytes."""
    try:
        with _index_transaction(gitdir) as tx:
            if not _on_branch(top, pending.branch, pending.tip):
                return res("skipped", "the branch moved during pull recovery; it will be retried")
            affected = _changed_paths(top, pending.head, pending.tip)
            staged = git(top, "diff", "--cached", "--name-only", "-z", "--no-renames", pending.tip,
                         env=tx.env).stdout.split("\0")
            stale = affected.intersection(staged)
            if stale:
                if pending.index_entries is None:
                    # Old journals lack per-path evidence; keep the original conservative check.
                    changed = stale if _index_hash(tx.real) != pending.index_hash else set()
                else:
                    current = _staged_entries(top, stale, tx.env)
                    changed = {path for path in stale
                               if current.get(path, ()) != pending.index_entries.get(path, ())}
                if changed:
                    return res("skipped", f"an interrupted pull left index entries to recover in "
                               f"{_path_summary(changed)}, but their staged state cannot be safely confirmed. "
                               "Inspect git diff --cached and save any staging you want; then use "
                               "git --literal-pathspecs reset -q HEAD -- <affected paths only> and rerun divan pull")
                # Two-way, index-only read-tree preserves unrelated staged work and sparse/index semantics.
                git(top, "read-tree", "-i", "-m", pending.head, pending.tip, env=tx.env)
                tx.prepare()
                tx.commit()
            (gitdir / RECOVERY).unlink(missing_ok=True)
    except _IndexBusy:
        return res("skipped", INTERRUPTED_INDEX)
    return None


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
    pending = _read_recovery(gitdir / RECOVERY)
    if pending and branch == pending.branch and (gitdir / "index.lock").exists():
        return res("skipped", INTERRUPTED_INDEX)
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
    repaired = False
    if pending:
        head = git(top, "rev-parse", "--verify", "-q", "HEAD", check=False).stdout.strip()
        if branch != pending.branch or head not in (pending.head, pending.tip):
            return res("skipped", f"the branch changed after an interrupted divan pull. Inspect git status "
                                  f"and the previous heads in {RECOVERY} before clearing it")
        if head == pending.tip:
            blocked = _recover_index(top, gitdir, pending, res)
            if blocked is not None:
                return blocked
            repaired, pending = True, None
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
    if pending:
        if head != pending.head:
            return res("skipped", "the branch moved during pull recovery; it will be retried")
        if (git(top, "merge-base", "--is-ancestor", pending.head, pending.tip, check=False).returncode != 0
                or git(top, "merge-base", "--is-ancestor", pending.tip, tip, check=False).returncode != 0):
            return res("skipped", f"the remote no longer contains the interrupted update. Keep local work and "
                                  f"inspect git status and {RECOVERY} before reconciling the branch")
        resumed = _fast_forward(top, gitdir, branch, pending.head, pending.tip, res)
        if resumed.status != "updated" or pending.tip == tip:
            return resumed
        head = pending.tip
    if head == tip:
        return res("current", "up to date (repaired the index after an interrupted pull)" if repaired else "up to date")
    if not head or git(top, "merge-base", "--is-ancestor", tip, head, check=False).returncode == 0:
        if not head:
            return res("skipped", "the local branch has no commits")
        return res("current", "up to date (your branch has commits the remote lacks)")
    if git(top, "merge-base", "--is-ancestor", head, tip, check=False).returncode != 0:
        counts = git(top, "rev-list", "--left-right", "--count", f"{head}...{tip}", check=False)
        ours, theirs = counts.stdout.split() if counts.returncode == 0 else ("?", "?")
        command = " ".join(["git", "-C", *map(_git_shell_arg, (str(top), "pull", "--rebase", remote, dbranch))])
        return res("skipped", f"your branch and {remote}/{dbranch} have diverged "
                              f"({ours} local-only, {theirs} remote-only commits); run {command}")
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
