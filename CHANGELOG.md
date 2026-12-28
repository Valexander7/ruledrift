# Changelog

## 0.1.0 - 2026-12-29

- Initial release of `ruledrift`, a zero-dependency offline CLI for auditing `CLAUDE.md` and `AGENTS.md` rules against real Claude Code and Codex session logs.
- Static instruction file auditor: token/line budget checks, dead local file path checks, and `CLAUDE.md` vs `AGENTS.md` drift detection.
- Deterministic rule extractor and compliance scorer for tool replacement rules, safety bans, style rules, required test commands, and custom `.ruledrift.json` rules.
- Streaming read-only parsers for Claude Code (`~/.claude/projects/`) and OpenAI Codex (`~/.codex/sessions/` and `archived_sessions/`).
- High-precision agent reliability metrics: unverified test-pass claims, human pushback rate and top trigger tool, 3+ error retry streaks, shell sleep loops, and risky commands.
- Automatic `.claude/settings.json` hard-hook generator (`ruledrift hooks` and `--apply`).
- Built-in `--demo`, `--redact`, `--json`, and `--fail-under` modes.
