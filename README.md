# ruledrift

[![CI](https://github.com/Valexander7/ruledrift/actions/workflows/ci.yml/badge.svg)](https://github.com/Valexander7/ruledrift/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/ruledrift.svg)](https://pypi.org/project/ruledrift/)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://github.com/Valexander7/ruledrift/blob/main/pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://github.com/Valexander7/ruledrift/blob/main/LICENSE)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen.svg)](https://github.com/Valexander7/ruledrift/blob/main/pyproject.toml)

**Find out which rules in your `CLAUDE.md` and `AGENTS.md` your AI coding agents actually break, and turn the broken ones into hard hooks.**

<p align="center">
  <img src="https://raw.githubusercontent.com/Valexander7/ruledrift/main/assets/demo.gif" alt="ruledrift terminal demo showing rule obedience scorecard and generated Claude Code hooks" width="820">
</p>

## Why ruledrift?

Markdown rules are suggestions. Models forget them under long contexts, skip tests before saying "done", and fall back to habits like `npm` instead of `pnpm` or shell `sleep` polling loops.

`ruledrift` runs **100% locally and offline** (zero API keys, zero dependencies, read-only on your logs) to cross-check your written `CLAUDE.md` / `AGENTS.md` rules against your **real Claude Code and OpenAI Codex session history**, then generates copy-pasteable `.claude/settings.json` hooks that deterministically block the rules your agent keeps ignoring.

## Quick start (1 command, zero setup)

Run inside any repository:

```sh
uvx ruledrift
```

Or audit **all** local Claude Code and Codex sessions on your machine:

```sh
uvx ruledrift --all
```

Want to see the scorecard first without touching your logs?

```sh
uvx ruledrift --demo
```

Safe to screenshot and share on Reddit, X, or Slack (strips repo names, file paths, and command samples):

```sh
uvx ruledrift --all --redact
```

## Turn broken rules into hard hooks

When Markdown isn't enough, print deterministic Claude Code `PreToolUse` and `Stop` hooks for every broken rule:

```sh
uvx ruledrift hooks
```

Or safely merge them into `.claude/settings.json` without clobbering existing hooks:

```sh
uvx ruledrift hooks --apply
```

## What it checks

| Category | What `ruledrift` audits |
| --- | --- |
| **Instruction file health** | Line/token overhead burned every turn, missing local file paths referenced in `CLAUDE.md` / `AGENTS.md`, and `CLAUDE.md` vs `AGENTS.md` drift |
| **Rule obedience vs. reality** | Automatically extracts concrete rules (`use pnpm instead of npm`, `prefer rg over grep`, `always run pytest`, `never git push --force`, `no shell sleep`, `no em/en dashes`) plus optional `.ruledrift.json` custom rules and scores them against real tool calls |
| **Agent reliability & friction** | High-precision unverified test-pass claims (edited code with zero commands run after, or claimed pass after a failed test), human pushback rate and top trigger tool, 3+ consecutive error retry streaks, sleep loops, and risky shell commands (`git push --force`, `--no-verify`, `git reset --hard`, `rm -rf` outside temp dirs) |
| **Deterministic enforcement** | Generates portable `.claude/settings.json` `PreToolUse` and `Stop` hooks that exit with code `2` and explain the rule directly to Claude |

## Custom rules (`.ruledrift.json`)

Want to audit project-specific banned commands? Drop an optional `.ruledrift.json` in your repo root:

```json
{
  "rules": [
    {
      "id": "no_yarn",
      "kind": "forbid_cmd",
      "label": "Use pnpm instead of yarn",
      "forbidden": "yarn",
      "preferred": "pnpm"
    }
  ]
}
```

## CLI reference

```sh
ruledrift                        # Audit current repo + matching Claude Code & Codex logs
ruledrift /path/to/repo          # Audit a specific repo
ruledrift --all                  # Audit all local Claude Code + Codex sessions
ruledrift --days 30              # Limit to sessions modified in the last 30 days
ruledrift --since 2026-12-01     # Limit to sessions on or after YYYY-MM-DD
ruledrift --agent claude         # Filter by agent: claude, codex, or all (default)
ruledrift --redact               # Strip repo names, paths, and command samples
ruledrift --json                 # Machine-readable JSON report
ruledrift --fail-under 80        # Exit 1 if score < 80 (useful in CI)
ruledrift hooks [--apply]        # Print or merge deterministic Claude Code hooks
ruledrift --demo                 # Run end-to-end showcase on sample data
```

## Install permanently

```sh
uv tool install ruledrift
# or
pipx install ruledrift
```

## Privacy & safety

- **100% offline & zero dependencies:** Uses only the Python 3.9+ standard library. Makes zero network requests.
- **Read-only on logs:** Only reads `~/.claude/projects/` and `~/.codex/sessions/` (plus `archived_sessions/`). Never edits or uploads session history.
- **No silent repo edits:** `ruledrift hooks` prints JSON to stdout by default and only touches `.claude/settings.json` when you explicitly pass `--apply`.

## License

MIT License. Maintained by [Valexander7](https://github.com/Valexander7).
