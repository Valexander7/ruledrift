# ruledrift

Pure Python 3.9+ stdlib CLI (zero third-party runtime dependencies).

## Rules

- Run `python3 -m unittest discover -s tests -v` after any code change.
- Never add third-party runtime dependencies to `pyproject.toml`.
- Keep all session parsing read-only and offline; never make network calls from the package.
- Keep false-positive rate near zero: only report verifiable rule breaks, missing paths, or failed/missing verification runs.
- Never leak personal paths, repo names, or message contents in `--redact` mode or in tests.
