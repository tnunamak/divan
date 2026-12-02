# divan

Search and write several markdown knowledge bases ("corpora") from one command. Each corpus is its own git repo; divan is only the tool. A repo works with zero config.

## Install

```
uv tool install ~/code/divan-tool
```

## Quick start (one repo, no config)

```
divan find "retry backoff" --path ~/code/notes
divan check --path .
```

## Config

`~/.config/divan/config.toml` (override the path with `DIVAN_CONFIG`) names corpora and groups them into profiles. Pick a profile with `--profile`, then `DIVAN_PROFILE`, then `default`.

```toml
[corpora.notes]
path = "~/code/notes"

[corpora.team]
path = "~/code/team-knowledge"
remote = "git@github.com:acme/team-knowledge.git"   # informational

[profiles.default]            # the owner: search everything, write private notes
corpora = ["notes", "team"]
write = "notes"

[profiles.team]               # a team task: opens only the team corpus and its index
corpora = ["team"]
write = "team"

[check]
denylist_file = "~/.config/divan/denylist.txt"   # one literal or regex per line; stays local
```

A profile opens only its own corpora's paths and index files (`~/.cache/divan/<corpus>.sqlite`, override the directory with `DIVAN_CACHE`). Labels are not the privacy boundary; the repo and the profile are.

### Per-corpus `divan.toml` (optional)

```toml
[corpus]
shared = true            # turns on the strict leak checks in `divan check`

[[collections]]
name = "findings"
path = "findings/*/*.md"            # glob or list of globs; first match wins
template = "templates/finding.md"   # placeholders: {{title}} {{date}} {{slug}}
required = ["title", "status"]
severity = "error"                  # "warn" (default) or "error"
weight = 1.5                        # search multiplier

[[collections]]
name = "case-studies"
path = "case-studies/**"
search = false                      # only with --all or --collection

[check]
allow_emails = ["*@example.com"]
```

Undeclared files belong to no collection and stay searchable.

## Commands

- `divan find QUERY [--corpus C] [--collection X] [--all] [-n 8] [--json]` ranked search (SQLite FTS5, Porter stemming; title/tags/body weight 6/4/1). Results are grouped per corpus, never blended. Files one folder deep outrank deeper ones (x0.6), times the collection weight. `INDEX*.md`, `README.md` and `_template.md` are not indexed.
- `divan new --title T [--corpus C] [--collection X] [--dir SUB]` create an entry; refuses to overwrite; prints the path.
- `divan land FILE... -m MSG` commit exactly those files on the fetched destination branch and push that commit; retry if the branch moves for other files; stop with a conflict if someone changed the same note since your copy. It refuses when the remote's fetch and push URLs differ. It never touches your working files or local branch: afterwards, run `git pull`. Runs `divan check` first for shared corpora. Only your files are published. `land` builds its commit directly, so the repo's commit hooks do not run; a corpus that regenerates committed index files in a hook should keep using plain git.
- `divan check [FILE...] [--corpus C] [--path DIR] [--explain] [--json]` frontmatter, required fields, and (shared corpora) leaks: local paths, private IPs, emails, secrets, links to unshared corpora (`corpus:path`), denylist hits. Exits non-zero on errors.
- `divan list [--corpus C] [--collection X] [--where key=value] [--fields a,b] [--json]` replaces hand-kept index files.
- `divan corpora` the active profile, corpora, collections and index freshness.

Frontmatter is parsed as YAML with 1.2-style booleans (`no` stays a string).

## CI

Copy `examples/ci-divan-check.yml` into a corpus repo's `.github/workflows/`.

## Develop

```
uv run pytest
```
