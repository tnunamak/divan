# Agent instructions for divan

divan is a small Python CLI (`src/divan/`) that searches and writes markdown
knowledge-base repos. Read `README.md` first.

## Run the tests

```bash
uv sync
uv run python -m pytest -q
```

Use `uv run python -m pytest`, not `uv run pytest`. Tests use temporary repos and
caches (`tests/conftest.py`). Never point a test at a real config or corpus.

## Invariants the tests protect

Do not weaken these. Each has tests in `tests/`.

- **A profile is confinement.** `--path` and `--profile`/`DIVAN_PROFILE` are mutually exclusive. Only the profile's own corpus roots are resolved or opened (`test_isolation.py`, `test_confinement.py`).
- **Paths stay inside the corpus.** Every read and write goes through `safe.py`. Symlinks leaving the root are skipped, templates and `new` output cannot escape, and `check` rejects outside paths.
- **One cache per profile and root.** The cache file name is a hash of profile and root, the root is verified on open, refresh and query share one lock, and a cache folder inside a corpus is refused.
- **`land` publishes exactly the named files.**
  - Literal paths to existing regular files only; no globs, directories or symlinks.
  - The bytes `check` inspected are the bytes committed.
  - The commit is built on the fetched destination tip, so it is exactly one commit on top of it, and only the named paths differ.
  - The push sends that SHA (never `HEAD`) with `--force-with-lease` on the fetched tip; a lost lease retries from a fresh fetch.
  - A named path that changed on the destination since the local copy's merge base is a conflict. Equal bytes are not.
  - A remote must have one push URL, equal to its fetch URL, and equal to the corpus's configured `remote` when one is set (on github.com, gitlab.com, bitbucket.org and codeberg.org ssh and https forms match; on any other host the addresses must be equal as text after lower-casing the host and dropping a trailing slash and an explicit default port; a trailing `.git` is kept there). Once validated, land uses that literal URL for ls-remote, fetch and every push attempt. Messages never print URLs.
  - The destination branch is the corpus config's `branch`, else the remote's default branch (`git ls-remote --symref`). The local upstream setting never picks it; if it cannot be determined, land refuses.
  - After a push, land does not touch the working tree, index or local branch.
  - It builds commits directly, so repo hooks do not run.
- **Threat model:** divan defends against content from corpora and clones, hook payloads, other local users, a remote that differs from the configured one, and races between its own processes; it does not defend against a process running as the same user (see `SECURITY.md`).
- **`check` is quiet on documentation.** Generic paths and private IPs are warnings by default, secrets need key shapes or long high-entropy values, and denylist hits are errors.

## Style

Few dependencies. Keep functions small and honest; do not add abstractions without a test that needs them.
