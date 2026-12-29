"""CLI entrypoint for ruledrift."""

from __future__ import annotations

import argparse
import datetime as _dt
import os
import sys
from typing import List, Optional, Sequence

from . import __version__
from .demo import run_demo_audit
from .hooks import merge_hooks_into_settings
from .models import AuditReport, SessionEventSummary
from .parsers import (
    discover_claude_session_files,
    discover_codex_session_files,
    parse_claude_session,
    parse_codex_session,
)
from .render import (
    render_hooks_output,
    render_terminal_report,
    report_to_json,
    should_use_color,
)
from .rules import (
    audit_instruction_file,
    collect_unique_rules,
    detect_instruction_drift,
    discover_instruction_files,
    load_custom_rules,
)
from .score import build_audit_report


def _parse_since(since_str: Optional[str]) -> Optional[float]:
    if not since_str:
        return None
    try:
        dt = _dt.datetime.strptime(since_str.strip(), "%Y-%m-%d")
        return dt.timestamp()
    except ValueError as exc:
        raise SystemExit(f"Invalid --since date '{since_str}'. Expected YYYY-MM-DD.") from exc


def run_audit(
    path: str,
    scan_all: bool = False,
    agent: str = "all",
    days: Optional[int] = None,
    since: Optional[str] = None,
    max_sessions: Optional[int] = None,
    include_global: bool = False,
    redacted: bool = False,
    claude_dir: Optional[str] = None,
    codex_dir: Optional[str] = None,
) -> AuditReport:
    """Run a live read-only audit against a repo or all local sessions."""
    repo_root = os.path.abspath(path)
    since_ts = _parse_since(since)

    inst_found = discover_instruction_files(
        repo_root=repo_root,
        include_global=include_global,
        global_only=scan_all,
    )
    inst_reports = [
        audit_instruction_file(ap, dp, kind, os.path.dirname(ap) if scan_all else repo_root)
        for ap, dp, kind in inst_found
    ]
    drift = detect_instruction_drift(inst_reports)
    custom_rules = [] if scan_all else load_custom_rules(repo_root)
    rules = collect_unique_rules(inst_reports, custom_rules=custom_rules)

    sessions: List[SessionEventSummary] = []
    target_repo = None if scan_all else repo_root

    if agent in ("all", "claude"):
        c_files = discover_claude_session_files(
            repo_root=target_repo,
            claude_dir=claude_dir,
            days=days,
            since_ts=since_ts,
            max_sessions=max_sessions,
        )
        for fp in c_files:
            sessions.append(parse_claude_session(fp, rules))

    if agent in ("all", "codex"):
        x_files = discover_codex_session_files(
            codex_dir=codex_dir,
            days=days,
            since_ts=since_ts,
            max_sessions=max_sessions if scan_all else None,
        )
        matched_codex = 0
        for fp in x_files:
            s = parse_codex_session(fp, rules, repo_root=target_repo)
            if s is not None:
                sessions.append(s)
                matched_codex += 1
                if max_sessions is not None and matched_codex >= max_sessions:
                    break

    label = "All local sessions" if scan_all else os.path.basename(repo_root) or repo_root
    return build_audit_report(
        target_label=label,
        mode="all" if scan_all else "repo",
        days=days,
        since=since,
        instruction_files=inst_reports,
        drift_warnings=drift,
        rules=rules,
        sessions=sessions,
        redacted=redacted,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ruledrift",
        description=(
            "Audit CLAUDE.md and AGENTS.md rules against your real Claude Code and "
            "Codex session logs, and turn broken rules into deterministic hooks."
        ),
    )
    parser.add_argument(
        "target",
        nargs="?",
        default=None,
        help="Subcommand ('hooks' or 'demo') or path to a repository (default: current directory).",
    )
    parser.add_argument(
        "extra_path",
        nargs="?",
        default=None,
        help="Optional repository path when using 'ruledrift hooks [PATH]'.",
    )
    parser.add_argument("--all", dest="scan_all", action="store_true", help="Scan all local Claude Code and Codex sessions across all projects.")
    parser.add_argument("--demo", action="store_true", help="Run an offline showcase audit on realistic sample data.")
    parser.add_argument("--agent", choices=("all", "claude", "codex"), default="all", help="Which agent logs to scan (default: all).")
    parser.add_argument("--days", type=int, default=None, help="Only scan sessions modified in the last N days.")
    parser.add_argument("--since", type=str, default=None, help="Only scan sessions modified on or after YYYY-MM-DD.")
    parser.add_argument("--max-sessions", type=int, default=None, help="Cap the number of most-recent sessions scanned per agent.")
    parser.add_argument("--include-global", action="store_true", help="Also audit ~/.claude/CLAUDE.md and ~/.codex/AGENTS.md.")
    parser.add_argument("--redact", action="store_true", help="Redact repo names, file paths, and command samples for safe sharing.")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output machine-readable JSON.")
    parser.add_argument("--apply", action="store_true", help="With 'ruledrift hooks', merge generated hooks into .claude/settings.json.")
    parser.add_argument("--fail-under", type=int, default=None, help="Exit with code 1 if the audit score is below N (useful in CI).")
    parser.add_argument("--color", action="store_true", help="Force ANSI colors even when piped.")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI colors.")
    parser.add_argument("--version", action="version", version=f"ruledrift {__version__}")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = _build_parser()
    args = parser.parse_args(argv)

    subcmd = "audit"
    repo_path = "."
    use_demo = bool(args.demo or args.target == "demo")

    if args.target == "hooks":
        subcmd = "hooks"
        if args.extra_path:
            repo_path = args.extra_path
    elif args.target is not None and args.target != "demo":
        repo_path = args.target

    color = should_use_color(force_color=args.color, no_color=args.no_color)

    if use_demo:
        report = run_demo_audit(redacted=args.redact)
    else:
        report = run_audit(
            path=repo_path,
            scan_all=args.scan_all,
            agent=args.agent,
            days=args.days,
            since=args.since,
            max_sessions=args.max_sessions,
            include_global=args.include_global,
            redacted=args.redact,
        )

    if subcmd == "hooks":
        if args.apply and not args.demo:
            settings_path = os.path.join(os.path.abspath(repo_path), ".claude", "settings.json")
            res = merge_hooks_into_settings(settings_path, report.hook_suggestions)
            print(f"Merged {res['added']} new hook(s) into {res['path']}.")
            return 0
        sys.stdout.write(render_hooks_output(report, color=color))
        return 0

    if args.as_json:
        sys.stdout.write(report_to_json(report) + "\n")
    else:
        sys.stdout.write(render_terminal_report(report, color=color))

    if args.fail_under is not None and report.score < args.fail_under:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
