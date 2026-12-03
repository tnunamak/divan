# divan

Search and write several markdown knowledge bases ("corpora") from one command. Each corpus is its own git repo; divan is only the tool. A repo works with zero config.

## Install

The PyPI package is `divan-cli`; the command is `divan`.

```
uv tool install divan-cli          # or: pipx install divan-cli
uvx --from divan-cli divan --help  # run once without installing
```

The installer sets up uv first if you lack it (it does not edit your shell rc files; it tells you how to add the folder to PATH). Download it, then run it. Add `--agents` to also run `divan agent setup -y`:

```
curl -fsSLo install.sh https://raw.githubusercontent.com/tnunamak/divan/main/install.sh && sh install.sh
sh install.sh --agents
```

The one-line pipe works too (`curl -fsSL https://raw.githubusercontent.com/tnunamak/divan/main/install.sh | sh`). The script is written so a download cut short fails to parse and runs nothing, but downloading first lets you read it and know the whole file arrived.

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/tnunamak/divan/main/install.ps1 -OutFile install.ps1; .\install.ps1
.\install.ps1 -Agents
```

Homebrew:

```
brew tap tnunamak/divan
brew trust --formula tnunamak/divan/divan
brew install tnunamak/divan/divan
```

Homebrew asks you to trust a formula from a third-party tap before it installs it; the `brew trust` line does that for this one formula only.

## Quick start (one repo, no config)

```
divan find "retry backoff" --path ~/notes
divan check --path .
```

## Set up your agent

Three commands give your coding agent the habit of searching before it researches and saving what it learns:

```
uv tool install divan-cli                                # 1. install divan
divan join https://github.com/<owner>/<knowledge-repo>   # 2. clone a knowledge base and register it
divan agent setup                                        # 3. install the plugin into Claude Code, Codex and Antigravity
```

`divan join <git-url> [--path P] [--name N] [--author A]` clones the repo (to `~/divan/<name>` unless you pass `--path`), adds it to `~/.config/divan/config.toml` without reformatting your file, adds it to `[profiles.default]` if you have that profile, and sets `[vars] author` if you pass `--author` and have none. Only https and ssh addresses are accepted (`https://…`, `ssh://…`, `git@host:path`); a local path or `file://` address needs `--allow-local`, and the clone never runs git hooks from your system or global git config. Running it again changes nothing. To start your own knowledge base, `git init` a folder and register it by hand (see Config).

`divan agent setup` finds Claude Code, Codex and Antigravity and runs each one's own plugin commands, which you can also run yourself:

```
claude plugin marketplace add tnunamak/divan && claude plugin install divan@divan
codex plugin marketplace add tnunamak/divan && codex plugin add divan@divan
agy plugin install https://github.com/tnunamak/divan
```

Flags: `--status` (show what is installed), `--json` (print the plan, change nothing), `--client claude|codex|antigravity`, `-y` (do not ask), `--remove`. divan never edits an agent's settings files. **Codex keeps the divan hooks inactive until you approve them**: open `/hooks` in Codex and trust them. `divan agent setup` and `--status` say so. Claude Code and Antigravity have no such step. For other agents, `npx skills add tnunamak/divan -g` installs the skill alone.

The plugin brings the skill and five hooks (four in Antigravity, which has no pre-compaction event). The hooks call `divan hook <agent> <event>` and do nothing if `divan` is not on PATH:

- Session start: a short reminder to search first, save after, and the corpora you can see (`divan guide <corpus>` before writing). It also starts a background `divan pull` (see Staying up to date) and names any corpus the last pull could not update.
- The first web search of a session is turned back once with "run `divan find` first"; every later call is allowed.
- After web research, a one-time reminder to save. If research happened and nothing was landed, the agent is asked once, before compaction and before stopping, to save it with `divan new` + `divan land` or say why nothing is durable.

Codex's built-in web search does not run hooks, so for Codex the check happens when the agent stops, not before the search. Antigravity's hooks can deny a tool call or keep the agent going at stop, but cannot add a note after a tool call, so it gets no after-research reminder.

### Staying up to date

Search reads your local clone, so divan keeps it current. At session start (and on `divan find`), if the last pull started more than an hour ago, divan starts `divan pull` in a detached background process and does not wait for it. Teammates' notes and anything a bot pushes show up within the hour without anyone running git.

A pull only fast-forwards, and only when nothing of yours can be lost:

- the clone is on the branch `land` publishes to, with no merge or rebase in progress, and its remote is the corpus's configured `remote`;
- your branch has no commits the remote lacks (if it has, the clones have diverged and the pull leaves it to you);
- every file the update changes is unchanged locally, or already holds exactly the incoming bytes. A note you landed is like that (land pushes it without committing it locally, which makes a plain `git pull` refuse); divan stages it and the fast-forward goes through.

The update is one transaction under git's own index lock, done on a private copy of the index that replaces the real one only at the end, so a git command you run at that moment fails with "index.lock exists" instead of having what you staged overwritten. Otherwise it changes nothing and records why, for example "local changes to notes/x.md differ from the incoming version". The next session note names that corpus, and `divan corpora` shows the last result and when the clone was last up to date. Run `divan pull` to retry and see the reason. Git runs unattended: no terminal prompt or password dialog, ssh in batch mode, each network call limited to 60 s, and the checkout runs no git hooks and no filters from your global git config. If a pull is killed in the middle of an update, git may later say `index.lock` exists; when no git command is running in that clone, delete `.git/index.lock` (git's usual advice). If the branch cannot be moved after the files were updated, the next pull finishes the job. Turn it off with `divan agent set auto_pull off`.

### Customise or turn off

Every behaviour can be changed without editing code. Settings live in an `[agent]` table in `~/.config/divan/config.toml`; hooks read them on every call, so changes apply at once.

```
divan agent config                      # effective settings, and where each came from
divan agent set search_first remind     # change one; the rest of your file is left as it is
DIVAN_AGENT=off claude                  # turn every hook off for one process
divan agent setup --remove              # undo what setup added (a marketplace you already had stays)
```

| Setting | Values (default first) | What it does |
| --- | --- | --- |
| `enabled` | `true`, `false` | Master switch for every hook. |
| `session_note` | `true`, `false` | The short note at session start. |
| `search_first` | `"deny-once"`, `"remind"`, `"off"` | First web search before `divan find`: deny it once, only remind, or do nothing. |
| `capture_reminder` | `true`, `false` | Remind to save after the first web research. |
| `compact_reminder` | `true`, `false` | Before compaction, remind to save unsaved research. |
| `stop_gate` | `"block-once"`, `"remind"`, `"off"` | Unsaved research at stop: block once, only show a note, or do nothing. |
| `gate_headless` | `true`, `false` (default) | Also apply the stop gate in headless runs such as `claude -p` or an Agent SDK program, where the last message is a result a parent reads. Off by default; the other checks still run there. |
| `auto_pull` | `true`, `false` | Update corpus clones from their remotes in the background, at most hourly (see Staying up to date). |
| `note_extra` | text or a file path | Appended to the session note, so a team or person can add their own rule. A relative path is read from the config's folder; at most 800 characters are used. |

To see exactly what an agent sends the hooks, set `DIVAN_HOOK_LOG=<dir>`: each call's raw stdin and output is saved there. **These files contain raw prompts and tool input, which can include secrets.** divan makes the folder `0700` and each file `0600`, writes nothing else there, and logs nothing if the folder already exists and is a symlink, is not yours, or has any group or other permission bits. Turn it on only while you capture, then delete the folder.

`DIVAN_AGENT=off` beats the config file. Every deny or block message ends with the one command that softens it, for example `To change this: divan agent set search_first remind (or off)`. With `stop_gate = "remind"`, Claude Code and Codex show you a note instead of blocking; Antigravity has no way to show one, so it behaves as `off`. An invalid value in the file is ignored (the default applies) and shown by `divan agent config`.

## Config

`~/.config/divan/config.toml` (override the path with `DIVAN_CONFIG`) names corpora and groups them into profiles. Pick a profile with `--profile`, then `DIVAN_PROFILE`, then the profile whose `roots` match the current folder or a folder above it, then `default`.

```toml
[corpora.notes]
path = "~/code/notes"

[corpora.team]
path = "~/code/team-knowledge"
remote = "git@github.com:acme/team-knowledge.git"   # land refuses to push anywhere else
branch = "main"                                      # optional; default: the remote's default branch

[profiles.default]            # the owner: search everything, write private notes
corpora = ["notes", "team"]
write = "notes"

[profiles.team]               # a team task: opens only the team corpus and its index
corpora = ["team"]
write = "team"
roots = ["~/work/*"]          # optional; picked when divan runs in or under a matching folder

[check]
denylist_file = "~/.config/divan/denylist.txt"   # one literal or regex per line; stays local
```

`roots` globs use the same rules as `exclude` (`*` stays inside one folder name); when several profiles match, the longest pattern wins, and a tie is an error. A relative root is read from the config file's folder. A profile opens only its own corpora's paths and index files (`~/.cache/divan/<corpus>.sqlite`, override the directory with `DIVAN_CACHE`). Labels are not the privacy boundary; the repo and the profile are.

### Per-corpus `divan.toml` (optional)

```toml
[corpus]
shared = true            # turns on the strict leak checks in `divan check`
guide = "docs/WRITING.md"   # what `divan guide` prints (default: AGENTS.md, CLAUDE.md, README.md)
exclude = ["INDEX*.md"]     # files that are not entries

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

Undeclared files belong to no collection and stay searchable. Indexing skips only the corpus's own root docs (`README.md`, `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`), the collections' `template` files and anything matching `[corpus] exclude`; a nested `README.md` is an entry like any other file.

`divan new` fills `{placeholders}` in `filename`, `dir` and the template (`{{name}}` there). Built in: `slug`, `date`, `title`. Add more with `--var key=value` or a `[vars]` table in the user config (for example `author = "alice"`). A missing placeholder is an error that names it. `--dir` replaces the collection's `dir` pattern. A folder-per-item corpus can say `dir = "{author}/{date}-{slug}"` with `filename = "TAKEAWAYS.md"`.

## Commands

- `divan find QUERY [--corpus C] [--collection X] [--all] [-n 8] [--json]` ranked search (SQLite FTS5, Porter stemming; title/tags/body weight 6/4/1). Results are grouped per corpus, never blended. Files one folder deep outrank deeper ones (x0.6), times the collection weight.
- `divan new --title T [--corpus C] [--collection X] [--dir SUB] [--var key=value]` create an entry; refuses to overwrite; prints the path.
- `divan land FILE... -m MSG` commit exactly those files on the fetched destination branch and push that commit; retry if the branch moves for other files; stop with a conflict if someone changed the same note since your copy. It refuses when the remote's fetch and push URLs differ, or when they differ from the corpus's `remote` in your config (on github.com, gitlab.com, bitbucket.org and codeberg.org the ssh and https forms of a repository match; on any other host the two addresses must be the same text apart from host case, a trailing slash, and an explicit default port (`notes` and `notes.git` differ there; on the four hosts `.git` is ignored), so `git@h:repo` and `ssh://git@h/repo` differ). It pushes to the corpus's `branch` if you set one, otherwise to the remote's default branch (read with `git ls-remote --symref`); your local upstream setting never picks the branch, and if the default branch cannot be read, land stops and asks you to set `branch`. It never touches your working files or local branch; the next `divan pull` (automatic, see Staying up to date) brings the local branch level, including the note you landed. Runs `divan check` first for shared corpora. Only your files are published. `land` builds its commit directly, so the repo's commit hooks do not run; a corpus that regenerates committed index files in a hook should keep using plain git.
- `divan check [FILE...] [--corpus C] [--path DIR] [--explain] [--json]` frontmatter, required fields, and (shared corpora) leaks: local paths, private IPs, emails, secrets, links to unshared corpora (`corpus:path`), denylist hits. Exits non-zero on errors.
- `divan list [--topics] [--corpus C] [--collection X] [--where key=value] [--since 7d] [--fields a,b] [--json]` replaces hand-kept index files. `--topics` prints one line per top-level folder (entries, top 3 tags, else title words) in place of a hand-made root `INDEX.md`; divan never requires `INDEX.md`. `--since 7d|2w|3m` keeps entries dated that recently (frontmatter `date`, `updated` or `created`, else file mtime).
- `divan pull [--corpus C] [--json] [--quiet]` update each corpus clone from its remote by fast-forward only (see Staying up to date). Exits 1 if a pull failed.
- `divan join URL [--path P] [--name N] [--author A]` clone a knowledge-base repo and register it (see Set up your agent).
- `divan agent setup [--status] [--json] [--client C] [-y] [--remove]` install the plugin into Claude Code, Codex and Antigravity through their own CLIs.
- `divan agent config [--json]` and `divan agent set KEY VALUE` show and change the hook settings (see Customise or turn off).
- `divan guide [CORPUS]` print the corpus guide (how to write to it): `[corpus] guide = "..."` in its `divan.toml`, else `AGENTS.md`, `CLAUDE.md`, `README.md`. `divan new` ends with a line pointing at it.
- `divan hook AGENT EVENT` the hook entry point the plugin calls; reads JSON on stdin.
- `divan skill` prints the agent skill (SKILL.md) for installing into an agent harness.
- `divan corpora` the active profile, corpora, collections, index freshness and the last pull's result.

Frontmatter is YAML between `---` lines, parsed with 1.2-style booleans (`no` stays a string), or TOML between `+++` lines. An entry whose `status` is `superseded`, `deprecated` or `repealed`, or that has a `superseded_by`, is left out of `find` unless you pass `--all` or `--collection`.

## CI

Copy `examples/ci-divan-check.yml` into a corpus repo's `.github/workflows/`.

## Develop

```
uv run python -m pytest -q
```

See `CONTRIBUTING.md`, `SECURITY.md` (what divan does not protect against) and `CHANGELOG.md`. Licensed under Apache-2.0.
