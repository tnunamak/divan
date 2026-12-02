# divan

Search and write several markdown knowledge bases ("corpora") from one command. Each corpus is its own git repo; divan is only the tool. A repo works with zero config.

## Install

```
uv tool install git+https://github.com/tnunamak/divan
# or: pipx install git+https://github.com/tnunamak/divan
```

## Quick start (one repo, no config)

```
divan find "retry backoff" --path ~/notes
divan check --path .
```

## Set up your agent

An agent can follow these steps by itself. Ask the user where their notes live (or where to create them); do not assume a path.

1. Install divan (see above) and check `divan --help` runs.
2. Register a corpus. A corpus is a git repo of markdown files. Use the user's existing notes repo, or create one: `git init <dir>`. Write `~/.config/divan/config.toml` (or the path in `DIVAN_CONFIG`):

   ```toml
   [corpora.notes]
   path = "<the user's notes directory>"

   [profiles.default]
   corpora = ["notes"]
   write = "notes"
   ```

   Run `divan corpora` to confirm.
3. Install the skill into the user's agent harness. Print it with `divan skill` and save it where the harness reads skills, for example:

   ```
   mkdir -p ~/.claude/skills/divan && divan skill > ~/.claude/skills/divan/SKILL.md   # Claude Code
   mkdir -p ~/.codex/skills/divan && divan skill > ~/.codex/skills/divan/SKILL.md     # Codex
   ```

4. Add a standing rule to the user's always-on agent instructions (for example `~/.claude/CLAUDE.md` or `~/.codex/AGENTS.md`):

   ```
   Before researching a topic, search with `divan find "<query>"`. Save durable findings with `divan new` and `divan land`.
   ```

5. Try it: `divan new --title "First note"`, edit the file, then `divan land <file> -m "add first note"` (needs a git remote; without one it commits locally).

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
filename = "{slug}.md"              # what `divan new` calls the file (default shown)
dir = "{author}/{date}-{slug}"      # folder pattern for `divan new`, from the corpus root

[[collections]]
name = "case-studies"
path = "case-studies/**"
search = false                      # only with --all or --collection

[check]
allow_emails = ["*@example.com"]
```

Undeclared files belong to no collection and stay searchable.

`divan new` fills `{placeholders}` in `filename`, `dir` and the template (`{{name}}` there). Built in: `slug`, `date`, `title`. Add more with `--var key=value` or a `[vars]` table in the user config (for example `author = "alice"`). A missing placeholder is an error that names it. `--dir` replaces the collection's `dir` pattern. A folder-per-item corpus can say `dir = "{author}/{date}-{slug}"` with `filename = "TAKEAWAYS.md"`.

## Commands

- `divan find QUERY [--corpus C] [--collection X] [--all] [-n 8] [--json]` ranked search (SQLite FTS5, Porter stemming; title/tags/body weight 6/4/1). Results are grouped per corpus, never blended. Files one folder deep outrank deeper ones (x0.6), times the collection weight. `INDEX*.md`, `README.md` and `_template.md` are not indexed.
- `divan new --title T [--corpus C] [--collection X] [--dir SUB] [--var key=value]` create an entry; refuses to overwrite; prints the path.
- `divan land FILE... -m MSG` commit exactly those files on the fetched destination branch and push that commit; retry if the branch moves for other files; stop with a conflict if someone changed the same note since your copy. It refuses when the remote's fetch and push URLs differ. It never touches your working files or local branch: afterwards, run `git pull`. Runs `divan check` first for shared corpora. Only your files are published. `land` builds its commit directly, so the repo's commit hooks do not run; a corpus that regenerates committed index files in a hook should keep using plain git.
- `divan check [FILE...] [--corpus C] [--path DIR] [--explain] [--json]` frontmatter, required fields, and (shared corpora) leaks: local paths, private IPs, emails, secrets, links to unshared corpora (`corpus:path`), denylist hits. Exits non-zero on errors.
- `divan list [--corpus C] [--collection X] [--where key=value] [--fields a,b] [--json]` replaces hand-kept index files.
- `divan skill` prints the agent skill (SKILL.md) for installing into an agent harness.
- `divan corpora` the active profile, corpora, collections and index freshness.

Frontmatter is parsed as YAML with 1.2-style booleans (`no` stays a string).

## CI

Copy `examples/ci-divan-check.yml` into a corpus repo's `.github/workflows/`.

## Develop

```
uv run python -m pytest -q
```

See `CONTRIBUTING.md`, `SECURITY.md` (what divan does not protect against) and `CHANGELOG.md`. Licensed under Apache-2.0.
