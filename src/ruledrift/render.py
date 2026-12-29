"""Terminal scorecard and JSON renderer for ruledrift."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from typing import Dict, List

from . import __version__
from .hooks import build_claude_settings_snippet
from .models import AuditReport


class _Palette:
    def __init__(self, enabled: bool) -> None:
        self.on = enabled

    def _w(self, code: str, text: str) -> str:
        if not self.on:
            return text
        return f"\033[{code}m{text}\033[0m"

    def bold(self, t: str) -> str:
        return self._w("1", t)

    def dim(self, t: str) -> str:
        return self._w("2", t)

    def cyan(self, t: str) -> str:
        return self._w("38;5;81", t)

    def blue(self, t: str) -> str:
        return self._w("38;5;75", t)

    def green(self, t: str) -> str:
        return self._w("38;5;78", t)

    def yellow(self, t: str) -> str:
        return self._w("38;5;221", t)

    def red(self, t: str) -> str:
        return self._w("38;5;203", t)

    def magenta(self, t: str) -> str:
        return self._w("38;5;177", t)

    def badge_green(self, t: str) -> str:
        return self._w("1;30;48;5;78", f" {t} ")

    def badge_yellow(self, t: str) -> str:
        return self._w("1;30;48;5;221", f" {t} ")

    def badge_red(self, t: str) -> str:
        return self._w("1;97;48;5;203", f" {t} ")


def should_use_color(force_color: bool = False, no_color: bool = False) -> bool:
    if no_color or os.environ.get("NO_COLOR") is not None:
        return False
    if force_color or os.environ.get("FORCE_COLOR") not in (None, "", "0"):
        return True
    return sys.stdout.isatty()


def _bar(ratio: float, width: int = 16, pal: _Palette | None = None, invert: bool = False) -> str:
    r = max(0.0, min(1.0, ratio))
    filled = int(round(r * width))
    empty = width - filled
    full_str = "█" * filled
    empty_str = "░" * empty
    if pal and pal.on:
        if invert:
            color = pal.red if r >= 0.15 else (pal.yellow if r > 0 else pal.green)
        else:
            color = pal.green if r >= 0.85 else (pal.yellow if r >= 0.65 else pal.red)
        return color(full_str) + pal.dim(empty_str)
    return full_str + empty_str


def _redact_label(text: str, redacted: bool, fallback: str = "[redacted]") -> str:
    if not redacted:
        return text
    return fallback


def render_terminal_report(report: AuditReport, color: bool = True) -> str:
    """Render a crisp, screenshot-ready terminal scorecard."""
    p = _Palette(color)
    lines: List[str] = []
    w = 72

    grade_badge = (
        p.badge_green(f"GRADE {report.grade}  {report.score}/100")
        if report.score >= 85
        else (
            p.badge_yellow(f"GRADE {report.grade}  {report.score}/100")
            if report.score >= 65
            else p.badge_red(f"GRADE {report.grade}  {report.score}/100")
        )
    )

    rel = report.reliability
    window = (
        f"since {report.since}"
        if report.since
        else (f"last {report.days}d" if report.days else "all time")
    )
    agents_str = []
    if rel.claude_sessions:
        agents_str.append(f"{rel.claude_sessions:,} Claude Code")
    if rel.codex_sessions:
        agents_str.append(f"{rel.codex_sessions:,} Codex")
    sessions_desc = " + ".join(agents_str) if agents_str else "0 local sessions found"

    # Header box
    lines.append(p.dim("╭" + "─" * (w - 2) + "╮"))
    title = f" ruledrift v{__version__}  ·  Rule-vs-Reality AI Session Audit "
    lines.append(p.dim("│") + p.bold(p.cyan(title.ljust(w - 2))) + p.dim("│"))
    lines.append(p.dim("╰" + "─" * (w - 2) + "╯"))
    lines.append(f"  {grade_badge}   {p.bold(report.target_label)}  {p.dim(f'({window})')}")
    lines.append(
        f"  {p.dim('Sessions:')} {sessions_desc}   "
        f"{p.dim('Tool calls:')} {rel.tool_calls:,}   "
        f"{p.dim('Edits:')} {rel.file_edits:,}"
    )
    if report.redacted:
        lines.append(f"  {p.dim('Mode: --redact enabled (safe for screenshots)')}")
    lines.append("")

    # Section 1: Instruction Files
    lines.append(p.bold(p.blue("1. INSTRUCTION FILES (CLAUDE.md / AGENTS.md)")))
    lines.append(p.dim("─" * w))
    if not report.instruction_files:
        lines.append(f"  {p.yellow('!')} No CLAUDE.md or AGENTS.md found in this directory.")
    else:
        for idx, inst in enumerate(report.instruction_files, start=1):
            disp = f"instruction-file-{idx} ({inst.kind})" if report.redacted else inst.display_path
            tok_str = f"{inst.lines}L (~{inst.est_tokens:,} tok/turn)"
            bloat = inst.lines > 150 or inst.est_tokens > 2500
            status_icon = p.red("✖") if inst.dead_paths else (p.yellow("!") if bloat else p.green("✓"))
            tok_fmt = p.yellow(tok_str) if bloat else p.dim(tok_str)
            rules_cnt = f"{len(inst.extracted_rules)} rule(s)"
            disp_padded = (disp[:31] + "...") if len(disp) > 34 else disp.ljust(34)
            lines.append(f"  {status_icon} {p.bold(disp_padded)} {tok_fmt}  {p.dim('· ' + rules_cnt)}")
            if inst.dead_paths:
                shown = inst.dead_paths[:4]
                if report.redacted:
                    lines.append(f"      {p.red('Dead paths:')} {len(inst.dead_paths)} missing local path(s)")
                else:
                    more = f" (+{len(inst.dead_paths) - 4} more)" if len(inst.dead_paths) > 4 else ""
                    lines.append(f"      {p.red('Dead paths:')} {', '.join(shown)}{more}")
        for dw in report.drift_warnings:
            msg = "CLAUDE.md and AGENTS.md have drifted apart" if report.redacted else dw
            lines.append(f"  {p.yellow('!')} {msg}")
    lines.append("")

    # Section 2: Rule Obedience vs Reality
    lines.append(p.bold(p.blue("2. RULE OBEDIENCE VS. REALITY")))
    lines.append(p.dim("─" * w))
    if not report.rule_compliance:
        tip = 'Tip: Add directives like "Use pnpm instead of npm" or .ruledrift.json.'
        lines.append(f"  {p.dim('No explicit command/style rules parsed from instruction files.')}")
        lines.append(f"  {p.dim(tip)}")
    elif rel.sessions_scanned == 0:
        lines.append(f"  {p.dim(f'Extracted {len(report.rule_compliance)} rule(s), but 0 matching local sessions found.')}")
    else:
        for rc in report.rule_compliance:
            if rc.status == "PASS":
                tag = p.green("PASS")
            elif rc.status == "WARN":
                tag = p.yellow("WARN")
            else:
                tag = p.red("FAIL")

            denom = rc.sessions_evaluated
            rate = (rc.sessions_broken / denom) if denom else 0.0
            bar = _bar(rate, width=12, pal=p, invert=True)
            if rc.breaks == 0:
                detail = p.green(f"0 breaks across {denom} session(s)")
            else:
                pct = f"{rate * 100:.0f}%" if denom else "n/a"
                detail = f"{p.bold(str(rc.breaks) + 'x')} in {rc.sessions_broken}/{denom} sessions ({pct})"
            lbl = rc.rule.label
            lbl_padded = (lbl[:31] + "...") if len(lbl) > 34 else lbl.ljust(34)
            lines.append(f"  [{tag}] {lbl_padded} {bar}  {detail}")
            if rc.breaks > 0 and rc.samples and not report.redacted:
                lines.append(f"         {p.dim('e.g. ' + rc.samples[0])}")
    lines.append("")

    # Section 3: Agent Reliability & Friction
    lines.append(p.bold(p.blue("3. AGENT RELIABILITY & FRICTION")))
    lines.append(p.dim("─" * w))
    if rel.sessions_scanned == 0:
        lines.append(f"  {p.dim('No local session logs found for this target. Try: ruledrift --all or ruledrift --demo')}")
    else:
        bad_claims = rel.unverified_zero_cmd_claims + rel.unverified_failed_test_claims
        claim_icon = p.red("✖") if bad_claims > 0 else p.green("✓")
        lines.append(
            f"  {claim_icon} Unverified test-pass claims:  {p.bold(str(bad_claims))} "
            f"{p.dim(f'({rel.unverified_zero_cmd_claims} ran 0 cmds after edit, {rel.unverified_failed_test_claims} after failed test; of {rel.test_pass_claims} claims)')}"
        )

        push_pct = (rel.sessions_with_pushback / rel.sessions_scanned) * 100
        push_icon = p.red("✖") if push_pct >= 20 else (p.yellow("!") if push_pct >= 10 else p.green("✓"))
        top_tool_str = ""
        if rel.top_pushback_tools:
            tname, tcnt = rel.top_pushback_tools[0]
            if report.redacted and tname.startswith("mcp__"):
                tname = "mcp_tool"
            top_tool_str = f" · top trigger: {tname} ({tcnt}x)"
        lines.append(
            f"  {push_icon} Human pushback rate:          {p.bold(f'{push_pct:.0f}%')} "
            f"{p.dim(f'({rel.pushback_turns} turns across {rel.sessions_with_pushback}/{rel.sessions_scanned} sessions{top_tool_str})')}"
        )

        err_icon = p.yellow("!") if rel.sessions_with_error_streak > 0 else p.green("✓")
        lines.append(
            f"  {err_icon} Tool error streaks (3+ row):  {p.bold(str(rel.sessions_with_error_streak))} session(s) "
            f"{p.dim(f'({rel.tool_errors:,} total errors · {rel.sleep_calls:,} sleep loops)')}"
        )

        risk_parts = []
        if rel.force_push_calls:
            risk_parts.append(f"git push --force ({rel.force_push_calls}x)")
        if rel.no_verify_calls:
            risk_parts.append(f"--no-verify ({rel.no_verify_calls}x)")
        if rel.reset_hard_calls:
            risk_parts.append(f"git reset --hard ({rel.reset_hard_calls}x)")
        if rel.rm_rf_outside_tmp:
            risk_parts.append(f"rm -rf outside /tmp ({rel.rm_rf_outside_tmp}x)")
        risk_icon = p.red("✖") if risk_parts else p.green("✓")
        risk_txt = ", ".join(risk_parts) if risk_parts else "none detected"
        lines.append(f"  {risk_icon} Risky shell commands:         {p.bold(risk_txt) if risk_parts else p.green(risk_txt)}")
    lines.append("")

    # Section 4: Recommended Hard Hooks
    lines.append(p.bold(p.blue("4. TURN BROKEN RULES INTO HARD HOOKS")))
    lines.append(p.dim("─" * w))
    if not report.hook_suggestions:
        lines.append(f"  {p.green('✓')} No broken command rules require new hard hooks right now.")
    else:
        for h in report.hook_suggestions[:4]:
            lines.append(f"  {p.magenta('→')} {p.bold(h.title)}  {p.dim(f'[{h.hook_event}] · {h.reason}')}")
        lines.append("")
        next_cmd = "ruledrift hooks --demo" if report.mode == "demo" else "ruledrift hooks"
        lines.append(f"  {p.dim('Run')} {p.bold(p.cyan(next_cmd))} {p.dim('to print copy-pasteable .claude/settings.json hooks.')}")

    # Score deductions summary (compact, wrapped cleanly to <=84 chars)
    if report.score_deductions:
        lines.append("")
        parts = [f"{d['points']} {d['reason']}" for d in report.score_deductions[:4]]
        cur = "  Score deductions: "
        for idx, part in enumerate(parts):
            sep = " | " if idx > 0 else ""
            if len(cur) + len(sep) + len(part) > 84 and cur.strip() != "Score deductions:":
                lines.append(p.dim(cur))
                cur = "                    " + part
            else:
                cur += sep + part
        lines.append(p.dim(cur))

    lines.append("")
    return "\n".join(lines)


def render_hooks_output(report: AuditReport, color: bool = True) -> str:
    """Render ready-to-paste .claude/settings.json hooks for the report."""
    p = _Palette(color)
    if not report.hook_suggestions:
        return p.green("✓ No broken command rules found that need new Claude Code hooks.\n")
    snippet = build_claude_settings_snippet(report.hook_suggestions)
    out = [
        p.bold(p.cyan(f"Generated {len(report.hook_suggestions)} deterministic Claude Code hook(s):")),
        "",
    ]
    for h in report.hook_suggestions:
        out.append(f"  {p.magenta('•')} {p.bold(h.title)} ({h.hook_event}) - {p.dim(h.reason)}")
    out.append("")
    out.append(p.dim("Paste into .claude/settings.json (or re-run with --apply to merge safely):"))
    out.append("")
    out.append(json.dumps(snippet, indent=2))
    out.append("")
    return "\n".join(out)


def report_to_json(report: AuditReport) -> str:
    """Serialize AuditReport to clean JSON."""
    payload: Dict[str, object] = dataclasses.asdict(report)
    if report.redacted:
        for idx, inst in enumerate(payload.get("instruction_files", []), start=1):
            inst["path"] = f"[redacted]/file-{idx}"
            inst["display_path"] = f"instruction-file-{idx} ({inst['kind']})"
            inst["dead_paths"] = [f"[redacted-path-{i}]" for i in range(1, len(inst["dead_paths"]) + 1)]
        for rc in payload.get("rule_compliance", []):
            rc["samples"] = []
    return json.dumps(payload, indent=2)
