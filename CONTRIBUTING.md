# Contributing to ruledrift

Thank you for helping improve `ruledrift`.

## Principles

1. **Zero third-party runtime dependencies:** Keep everything in the Python 3.9+ standard library so `uvx ruledrift` stays fast and portable.
2. **Offline and read-only:** Session parsing must never make network requests or alter session logs.
3. **High precision over noisy guesses:** If a check produces false alarms on normal developer workflows, tighten it or leave it out.

## Local Setup & Tests

```sh
git clone https://github.com/Valexander7/ruledrift.git
cd ruledrift
PYTHONPATH=src python3 -W error::ResourceWarning -m unittest discover -s tests -v
```

## Good Pull Requests

- New log format adapters (Cursor, Gemini CLI, OpenCode, Windsurf) with unit tests using small synthetic fixtures (no personal logs).
- New deterministic rule extractors with both positive and negative (false-positive guard) test cases.
- Edge-case fixes for shell command parsing, path resolution, or hook generation.
