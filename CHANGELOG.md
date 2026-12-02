# Changelog

All notable changes to divan are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## 0.1.0

### Added

- `divan find`: ranked full-text search (SQLite FTS5, Porter stemming), grouped per corpus, with `--corpus`, `--collection`, `--all`, `-n` and `--json`.
- `divan new`, `divan list`, `divan corpora`, `divan check` and `divan skill`.
- `divan land`: publishes exactly the files you name. It builds the commit on the fetched remote branch, pushes that exact commit with a lease, stops with a conflict if someone changed the same note, and never touches your working files.
- User config with named corpora and profiles. A profile opens only its own corpora and index files.
- Optional `divan.toml` per corpus: collections, templates, required fields, weights, and strict leak checks for shared corpora with per-rule severity.
- Zero-config use on one repo with `--path DIR`, for CI.
