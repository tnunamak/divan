# Security Policy

## Reporting vulnerabilities

Please report security issues privately. Do not open a public issue for a
suspected vulnerability.

Preferred route: open a private GitHub security advisory draft at:

```text
https://github.com/tnunamak/divan/security/advisories/new
```

If private vulnerability reporting is not enabled, ask for a private channel
through the maintainer's GitHub profile, without exploit details in the public
issue.

Send enough detail to reproduce the issue: the divan version or commit, the
command you ran, a minimal config (no secrets), what you expected, and what
happened.

## What divan does and does not protect against

- A profile decides which repos divan opens and which index files it uses. It
  is a guard against mistakes, not OS isolation. Any process running as the
  same user can still read every corpus, the config file and the cache.
- The search index in `~/.cache/divan` (or `DIVAN_CACHE`) holds titles, tags and
  full text of every indexed note. Treat it as sensitive as the notes.
- `divan check` is a leak check, not a guarantee. It looks for known patterns
  (local paths, private IP addresses, email addresses, key-shaped tokens, links
  to unshared corpora, your denylist). A note can leak in ways it cannot see.
  Review shared content yourself.
- `divan land` publishes exactly the files you name, built on the remote
  branch, but it trusts the remote you configured. It builds its commit
  directly, so the repo's commit hooks do not run.
- divan never sends note content over the network. Only `git` talks to remotes.

## Scope

Reports are in scope when divan reads or writes outside the corpora of the
active profile, follows a symlink out of a corpus, publishes a file you did not
name, or shows content of an unlisted corpus.

## Supported versions

This project is pre-1.0. Security fixes target the main development line.
