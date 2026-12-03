# Changelog

All notable changes to divan are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## 0.2.4 - 2026-12-03

### Added

- divan runs natively on Windows: every command, the background pull and the agent hooks. Install it with the PowerShell installer `install.ps1`. `divan check` also flags Windows user paths (`C:\Users\<name>`). On Windows divan's private-folder checks do not run; `SECURITY.md` says what that means.
- A profile can name the folders it belongs to with `roots`. Run divan in or under one of them and it picks that profile without `--profile` or `DIVAN_PROFILE`. The longest matching pattern wins; when two profiles match equally, divan stops and asks you to choose.
- Entries can use TOML frontmatter between `+++` lines. An entry marked `superseded`, `deprecated` or `repealed`, or with a `superseded_by`, no longer shows up in `divan find` unless you pass `--all` or `--collection`.

### Fixed

- divan runs only the `git` and agent programs found through the absolute entries of `PATH`, never ones in the current folder. On Windows a `git.exe` or `claude.cmd` inside a cloned corpus would otherwise have run when you worked there.
- On Windows, `divan land` builds commits with forward-slash paths and normal file modes, and `divan new` refuses to write through a dangling link.

## 0.2.3 - 2026-12-02

### Added

- Corpus clones now stay up to date on their own. Before, search only ever saw what was in your clone, so teammates' notes and a bot's nightly digests never appeared unless you ran `git pull` by hand. At session start (and on `divan find`), at most once an hour, divan starts `divan pull` in the background. It fast-forwards each clone from its configured remote and never overwrites local work: a clone with local edits to an incoming file, local commits, another branch checked out or a merge in progress is left alone, and the reason is recorded. A note you landed no longer blocks the update (a plain `git pull` refuses it as an untracked file). The session note names any corpus the last pull could not update, and `divan corpora` shows the last result. Turn it off with `divan agent set auto_pull off`.
- `divan pull [--corpus C] [--json] [--quiet]` runs the same update on demand.

## 0.2.2 - 2026-12-02

### Fixed

- In Codex, a web search now counts as web research. Codex names its web tool `webrun`, which divan did not recognize, so Codex sessions got no "search your notes first" prompt, no reminder to save findings and no end-of-session check.
- If divan's hook state folder can be written by other users (early divan versions created it that way when the umask allowed group write), the hooks refuse it and then never ask the agent to search first or stop it at the end. `divan agent config` now warns about this, and `divan agent setup` makes the folder private (0700) when you own it.

## 0.2.1 - 2026-12-02

### Fixed

- `divan agent set` and `divan join` edit a symlinked config (for example one managed by stow from a dotfiles repo) at its target, so the link stays in place. A dangling or looping link is refused instead of creating a config where it points.

## 0.2.0 - 2026-12-02

### Changed

- `divan find` also searches each entry's frontmatter `summary` (or `description`), so a one-line summary is enough to find an entry.
- Indexing no longer hard-codes which file names to skip. By default divan skips only a corpus's own docs at its root (`README.md`, `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`) and the files named as collection `template`s. Nested `README.md` files, `INDEX.md` and `INDEX-*.md` are indexed like any other file. A corpus adds exclusions with `[corpus] exclude = ["glob", ...]`.

### Fixed

- `divan agent setup` and `--remove` stop with exit 2 and change nothing if they cannot lock their state folder, instead of running without the lock.
- `divan agent setup` and `--remove` hold one lock from reading the ownership record through every agent CLI call to the last write, so a second concurrent run waits (up to 120 s, then stops with a clear message) instead of acting on stale state.
- `divan agent setup` updates its ownership record under a file lock, so two setups cannot lose each other's entries, and warns on stderr (without failing the install) if it cannot write the record.
- The remote check treats ssh and https as the same repository only on github.com, gitlab.com, bitbucket.org and codeberg.org. On any other host the two addresses must be equal as text after lower-casing the host, dropping a trailing slash and an explicit default port (a trailing `.git` is kept there): scp-style and `ssh://` forms differ, and so do different login users.
- `divan land` runs every git command with hooks off, so a `pre-push` hook cannot run.
- Hook state and the hook log folder are opened once with `O_DIRECTORY|O_NOFOLLOW` and used by descriptor: a symlinked, foreign or group/other-writable state folder is refused (the hook allows silently), and pruning deletes only old regular files with divan's own marker names. An existing `DIVAN_HOOK_LOG` folder must be private (yours, no group or other bits).
- A closed stdout pipe makes a hook exit 0 quietly.
- The remote check keeps a non-default port in a repository's identity (`ssh://host:2222/o/r` is not `git@host:o/r`).
- `install.sh` is one brace group, so a download cut at any byte fails to parse and runs nothing; the README now says to download the file, then run it.
- The release's Homebrew step is two jobs: one renders the formula with the repository's code and no secrets; the other holds the tap deploy key, runs no repository code and only pushes the rendered file with git.
- `divan land` checks the remote's URLs against the corpus config before any network contact.
- `divan join` checks files out with no global or system git config, so a repository's `.gitattributes` cannot trigger your own filter drivers.
- The hook deadline now stays armed through the last byte of output (and the log writes), and exits 0 at once if a blocked write overruns it.
- `DIVAN_HOOK_LOG` folders are created `0700` and files `0600`; a folder others can write to is not used.
- Release: tests and build run on one checkout; the publish job verifies the tested files' digests and that the tag still names the tested commit, with no repo code in it; the Homebrew job renders from the tested commit and sdist digest and loads the tap key only after rendering. Tags must be exactly `vX.Y.Z`.
- `install.sh` runs everything inside `main()`, so a truncated download does nothing, and saves the uv installer to a temporary file instead of piping it into a shell.
- Every hook run has a hard 3 s deadline (no output, exit 0), covering a stdin that never closes and slow transcript reads.
- Hook flags are one marker file each, so overlapping hooks cannot erase each other's `found`, `researched` or `landed`.
- `divan agent setup --remove` removes only what setup added (plugin included); a plugin you installed yourself is left alone. An "already" reply is recognised per agent and never recorded as divan's.
- `divan land` pushes to the corpus's `branch` (new optional setting) or the remote's default branch, never the local upstream's; it stops if the default cannot be read.
- Hooks say "once" only once: a deny or block needs a durable per-session marker won atomically; with no session id, an unwritable state folder or a lost race the hook allows silently. Web search in a helper agent is no longer denied. Hook input is capped at 1 MB and the Codex rollout scan is bounded (tail, 4 MB, 1 s).
- `divan join` accepts only https and ssh addresses unless `--allow-local` is given, and clones without system or global git hooks.
- Concurrent config edits (`divan agent set`, `divan join`) take turns and refuse to overwrite a file that changed underneath them.
- `divan agent setup --remove` removes only what setup added; a marketplace that was already there is left alone, and one left by a failed install is cleaned up.
- `divan land` refuses to push when the push remote's URL differs from the corpus's configured `remote`.

### Added

- `divan --version`.
- The release tests also install the built wheel and sdist into fresh virtual environments and run `divan --version`, `--help`, `skill` and a hook call, check the version equals the tag, and check the packaged skill, hook and plugin files are present (`packaging/smoke.sh`).
- `[agent] gate_headless` (default false): the Stop gate no longer blocks or reminds in headless Claude runs (`CLAUDE_CODE_ENTRYPOINT` starting with `sdk`, such as `claude -p`), so a parent process keeps the result it reads. Set it true to gate them too. Codex and Antigravity are treated as interactive until a real headless payload is captured with `DIVAN_HOOK_LOG`.
- `DIVAN_HOOK_LOG=<dir>` records every hook call's raw stdin and output (for capturing real payloads).
- Plugin for Claude Code and Codex (`.claude-plugin/`, `.codex-plugin/`, `.agents/plugins/`): the skill plus five hooks. The skill now lives only at `skills/divan/SKILL.md`; `divan skill` prints the packaged symlink of it.
- `divan hook <agent> <event>`: session-start reminder, a one-time deny of the first web search until `divan find` has run, a save reminder after web research, and a one-time block at stop (and a reminder before compaction) when research happened and nothing was landed. No network; per-session state under the XDG state dir, pruned after 14 days; always exits 0. Codex's built-in web search skips hooks, so for Codex it is detected at stop from the rollout file.
- `divan agent setup` (`--status`, `--json`, `--client`, `-y`, `--remove`): installs the plugin through each agent's own CLI (Claude Code, Codex, Antigravity); never edits agent settings.
- Antigravity plugin (`.antigravity-plugin/`, root `hooks.json`): the skill plus SessionStart, PreToolUse (`search_web`, `read_url_content`), PostToolUse and Stop hooks.
- `[agent]` settings in the user config (`enabled`, `session_note`, `search_first`, `capture_reminder`, `compact_reminder`, `stop_gate`, `note_extra`), `divan agent config`, `divan agent set KEY VALUE` (edits the file in place and keeps the rest of it), and `DIVAN_AGENT=off`. Deny and block messages say how to soften them.
- `divan join <git-url> [--path] [--name] [--author]`: clone and register a corpus, preserving the config's formatting.
- `divan guide [corpus]` and `[corpus] guide` in `divan.toml`; `divan new` points at the guide.
- `divan list --since 7d`, and `divan list --topics` (one line per top-level folder: entry count and top 3 tags, else title words).
- Packaging: the PyPI name is `divan-cli` (the command stays `divan`); `install.sh` (installs uv if missing, then `uv tool install divan-cli`; `--agents` also runs `divan agent setup -y`); a Homebrew formula template and a release workflow (publishing a GitHub release `vX.Y.Z` checks the tag matches the package version, publishes to PyPI by trusted publishing and updates the tap by deploy key). Release notes stay in this file by hand.
- `divan agent setup` and `--status` say plainly that Codex keeps the divan hooks inactive until you approve them in `/hooks`.
- A collection can say what `divan new` creates: `filename` (default `{slug}.md`) and a `dir` folder pattern, with `{slug}`, `{date}`, `{title}` and your own placeholders from `--var key=value` or a `[vars]` table in the user config. Templates use the same names as `{{name}}`. This covers folder-per-item corpora such as `<person>/<date>-<topic>/TAKEAWAYS.md`.

## 0.1.0

### Added

- `divan find`: ranked full-text search (SQLite FTS5, Porter stemming), grouped per corpus, with `--corpus`, `--collection`, `--all`, `-n` and `--json`.
- `divan new`, `divan list`, `divan corpora`, `divan check` and `divan skill`.
- `divan land`: publishes exactly the files you name. It builds the commit on the fetched remote branch, pushes that exact commit with a lease, stops with a conflict if someone changed the same note, and never touches your working files.
- User config with named corpora and profiles. A profile opens only its own corpora and index files.
- Optional `divan.toml` per corpus: collections, templates, required fields, weights, and strict leak checks for shared corpora with per-rule severity.
- Zero-config use on one repo with `--path DIR`, for CI.
