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

## Threat model

**Defended.** Content that comes from outside you: corpora and clones (repo hooks, git filters,
`.gitattributes`, `divan.toml` values, note text); agent hook payloads; other local users; a git
remote that differs from the one the corpus config names (`land` will not push to it and `pull` will not
fetch from it); and races between divan's own processes (hooks, config edits, `land` retries, overlapping
pulls). A pull only fast-forwards, never overwrites a file whose local bytes differ from the incoming
ones, and checks out with repo hooks off and without global or system git config, so a corpus cannot
select a filter defined there.

**Not defended.** A process running as the same user. It can already edit `~/.config`,
`~/.local/state`, `.git/config` and your shell startup files, and divan cannot protect you from
changes you could make yourself. The state and log folders are trusted as your environment names
them (`XDG_STATE_HOME`, `DIVAN_HOOK_LOG`); divan pins only the final folder and what is inside it,
not the folders above it.

## Windows

On Windows divan runs the same commands, but its private-folder checks do not run: there is no owner
or mode check on the hook state and log folders, and no refusal of a folder others can write to. divan
relies on the default ACLs of your user-profile folder. Symlinks are still refused, and git is found
only through the absolute entries of `PATH`, never the current folder, on every platform.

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
  branch. If the corpus config names a `remote`, it refuses to push to any
  other address (ssh and https forms match only on github.com, gitlab.com, bitbucket.org and codeberg.org; on any other host the addresses must be the same text apart from host case, a trailing slash, and an explicit default port (`notes` and `notes.git` differ there; on the four hosts `.git` is ignored)); otherwise it trusts the remote git resolves. The branch is the corpus's
  `branch` or the remote's default, never the local upstream setting. It builds its commit
  directly, so the repo's commit hooks do not run.
- The plugin hooks (`divan hook`) run on every tool call of your agent. They
  read the hook JSON from stdin, write small per-session state files under
  `$XDG_STATE_HOME/divan` (pruned after 14 days), and make no network calls.
  They deny the first web search of a session once and block the first stop
  after unsaved research once; they never block twice and always exit 0, so a
  bug in them cannot trap your agent. When a hook cannot be sure it won the
  "once" (no session id, unwritable state folder) it allows silently. Input is
  capped at 1 MB. `DIVAN_HOOK_LOG=<dir>` (off by default) saves each call's raw
  input and output there, so treat that folder as sensitive. Each behaviour can be softened or turned
  off in the `[agent]` config table, or all at once with `DIVAN_AGENT=off`. They do not read note content.
  `divan agent setup` only runs each agent's own plugin commands; it does not
  edit agent settings files. Codex requires you to trust new hooks before they
  run.
- `divan join` takes only https and ssh git addresses (`--allow-local` opts in
  to local paths), and clones with system and global git hooks disabled.
- divan never sends note content over the network. Only `git` talks to remotes.

## Scope

Reports are in scope when divan reads or writes outside the corpora of the
active profile, follows a symlink out of a corpus, publishes a file you did not
name, or shows content of an unlisted corpus.

## Supported versions

This project is pre-1.0. Security fixes target the main development line.
