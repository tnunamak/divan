---
name: divan
description: Search and write the user's markdown knowledge bases (corpora) with the divan CLI. Use before researching a topic, and when saving findings.
---

# divan

1. Search before you research: `divan find "<query>"` (add `--json` to parse). Results are grouped per corpus; read the hits before redoing work. `divan corpora` shows what this profile can see. Clones update from their remotes in the background; if the session note says a corpus was not updated, run `divan pull` and fix the reason it prints (usually an unsaved local edit).
2. Before writing to a corpus, run `divan guide <corpus>` and follow it. To save a finding: `divan new --title "..." [--collection X]` prints a new file path. Fill it in, then `divan land <file> -m "<message>"`. Land only the files you wrote. `land` builds its commit directly, so repo commit hooks do not run; if the corpus regenerates committed files in a hook, use plain git instead.
3. Never write to a shared corpus unless `divan check` passes (`divan land` enforces it). Fix the errors; do not edit the corpus's `divan.toml` to silence them.
4. Findings are about the world. Do not copy private paths, hostnames, emails or secrets into a shared corpus.
5. Do not use `--corpus` to reach a corpus outside the active profile; if it is refused, the refusal is the answer.
