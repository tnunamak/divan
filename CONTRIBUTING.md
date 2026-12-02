# Contributing

Thanks for helping improve divan, a small CLI that searches and writes
markdown knowledge-base repos.

## Development setup

```bash
git clone https://github.com/tnunamak/divan
cd divan
uv sync
```

## Tests

```bash
uv run python -m pytest -q
```

Use `uv run python -m pytest`, not `uv run pytest`: the second form can pick up a
pytest from outside the project environment. Tests build their own temporary
repos and caches; they never touch your real config or notes. Add a test for
every behavior change, and for a bug fix write the test first and watch it fail.

Keep dependencies few: the standard library plus a YAML parser.

## Commit style

Keep commits small and reviewable. Open the message body with a short paragraph
in plain words about what a person using divan now sees or can do. Name internal
parts after it.

## Pull requests

Every pull request should say what changed, why, and how you tested it. Do not
commit real notes, tokens, local paths or hostnames; fixtures use `alice`,
`example.com` and `192.168.1.x`.

By contributing you agree to license your work under Apache-2.0.
