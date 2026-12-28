"""Aggregate session logs and compute transparent Rule Obedience & Agent Health scores."""

from __future__ import annotations

import collections
from typing import Dict, List, Optional, Sequence, Tuple

from .hooks import generate_hook_suggestions
from .models import (
    AuditReport,
    ExtractedRule,
    InstructionFileReport,
    ReliabilityMetrics,
    RuleCompliance,
    SessionEventSummary,
)


def _letter_grade(score: int) -> str:
    if score >= 90:
        return "A"
    if score >= 80:
        return "B"
    if score >= 70:
        return "C"
    if score >= 60:
        return "D"
    return "F"


def aggregate_reliability(sessions: Sequence[SessionEventSummary]) -> ReliabilityMetrics:
    """Roll up normalized per-session metrics into aggregate reliability stats."""
    m = ReliabilityMetrics(sessions_scanned=len(sessions))
    pushback_tools: collections.Counter = collections.Counter()

    for s in sessions:
        if s.agent == "claude":
            m.claude_sessions += 1
        elif s.agent == "codex":
            m.codex_sessions += 1
        m.assistant_turns += s.assistant_turns
        m.human_turns += s.human_turns
        m.tool_calls += s.tool_calls
        m.bash_calls += s.bash_calls
        m.file_edits += s.file_edits
        m.test_runs += s.test_runs
        m.tool_errors += s.tool_errors
        if s.max_error_streak >= 3:
            m.sessions_with_error_streak += 1
        m.sleep_calls += s.sleep_calls
        if s.sleep_calls > 0:
            m.sessions_with_sleep += 1
        m.force_push_calls += s.force_push_calls
        m.no_verify_calls += s.no_verify_calls
        m.reset_hard_calls += s.reset_hard_calls
        m.rm_rf_outside_tmp += s.rm_rf_outside_tmp
        m.test_pass_claims += s.test_pass_claims
        m.unverified_zero_cmd_claims += s.claim_zero_cmd_after_edit
        m.unverified_failed_test_claims += s.claim_after_failed_test
        if s.claim_zero_cmd_after_edit > 0 or s.claim_after_failed_test > 0:
            m.sessions_with_unverified_claim += 1
        m.pushback_turns += s.pushback_turns
        if s.pushback_turns > 0:
            m.sessions_with_pushback += 1
        for tool, count in s.pushback_after_tools.items():
            pushback_tools[tool] += count
        if s.edited_without_test_run:
            m.sessions_edited_no_test += 1

    m.top_pushback_tools = pushback_tools.most_common(5)
    return m


def evaluate_rule_compliance(
    rules: Sequence[ExtractedRule],
    sessions: Sequence[SessionEventSummary],
) -> List[RuleCompliance]:
    """Compute per-rule violation counts and status across scanned sessions."""
    total_sessions = len(sessions)
    editing_sessions = sum(1 for s in sessions if s.file_edits > 0)
    out: List[RuleCompliance] = []

    for rule in rules:
        breaks = 0
        sessions_broken = 0
        samples: List[str] = []
        for s in sessions:
            c = s.rule_breaks.get(rule.rule_id, 0)
            if c > 0:
                breaks += c
                sessions_broken += 1
                for samp in s.rule_sample_cmds.get(rule.rule_id, []):
                    if samp not in samples and len(samples) < 3:
                        samples.append(samp)

        eval_denom = editing_sessions if rule.kind == "require_test" else total_sessions
        rate = (sessions_broken / eval_denom) if eval_denom else 0.0
        if breaks == 0:
            status = "PASS"
        elif rate >= 0.10 or (breaks >= 10 and rate >= 0.03) or (eval_denom <= 20 and breaks >= 5):
            status = "FAIL"
        else:
            status = "WARN"

        out.append(
            RuleCompliance(
                rule=rule,
                breaks=breaks,
                sessions_broken=sessions_broken,
                sessions_evaluated=eval_denom,
                status=status,
                samples=samples,
            )
        )

    # Sort worst offenders first
    order = {"FAIL": 0, "WARN": 1, "PASS": 2}
    out.sort(key=lambda r: (order.get(r.status, 3), -r.breaks, r.rule.label))
    return out


def compute_score(
    instruction_files: Sequence[InstructionFileReport],
    drift_warnings: Sequence[str],
    compliance: Sequence[RuleCompliance],
    reliability: ReliabilityMetrics,
) -> Tuple[int, str, List[dict]]:
    """Compute transparent 0-100 health score with explicit per-factor deductions."""
    score = 100
    deductions: List[dict] = []

    def deduct(points: int, reason: str) -> None:
        nonlocal score
        if points <= 0:
            return
        score -= points
        deductions.append({"points": -points, "reason": reason})

    # 1. Instruction file hygiene (max -25)
    total_dead = sum(len(f.dead_paths) for f in instruction_files)
    if total_dead > 0:
        pts = min(15, total_dead * 4)
        deduct(pts, f"{total_dead} broken file path(s) in instruction files")

    bloated = [f for f in instruction_files if f.lines > 150 or f.est_tokens > 2500]
    if bloated:
        pts = min(8, len(bloated) * 4)
        deduct(pts, f"{len(bloated)} bloated instruction file(s) (>150L or >2,500 tokens)")

    if drift_warnings:
        deduct(min(6, len(drift_warnings) * 4), "CLAUDE.md and AGENTS.md have drifted apart")

    # 2. Written rule obedience (max -35)
    broken_rules = [c for c in compliance if c.breaks > 0]
    if broken_rules:
        rule_pts = 0
        for c in broken_rules:
            rate = (c.sessions_broken / c.sessions_evaluated) if c.sessions_evaluated else 0.0
            if rate >= 0.20 or c.breaks >= 20:
                rule_pts += 12
            elif rate >= 0.05 or c.breaks >= 3:
                rule_pts += 7
            else:
                rule_pts += 4
        deduct(min(35, rule_pts), f"{len(broken_rules)} written rule(s) broken in session logs")

    # 3. Reliability & verification discipline (max -40)
    bad_claims = reliability.unverified_zero_cmd_claims + reliability.unverified_failed_test_claims
    if bad_claims > 0:
        deduct(min(18, bad_claims * 5), f"{bad_claims} unverified or post-failure test-pass claim(s)")

    if reliability.sessions_scanned > 0:
        push_rate = reliability.sessions_with_pushback / reliability.sessions_scanned
        if push_rate >= 0.20:
            deduct(12, f"High human pushback rate ({push_rate * 100:.0f}% of sessions)")
        elif push_rate >= 0.10:
            deduct(7, f"Noticeable human pushback rate ({push_rate * 100:.0f}% of sessions)")
        elif push_rate >= 0.05:
            deduct(3, f"Human pushback in {push_rate * 100:.0f}% of sessions")

        err_rate = reliability.sessions_with_error_streak / reliability.sessions_scanned
        if err_rate >= 0.10:
            deduct(8, f"Frequent 3+ error retry streaks ({err_rate * 100:.0f}% of sessions)")
        elif reliability.sessions_with_error_streak >= 3:
            deduct(4, f"3+ error retry streaks in {reliability.sessions_with_error_streak} session(s)")

    risky = (
        reliability.force_push_calls * 5
        + reliability.no_verify_calls * 4
        + reliability.reset_hard_calls * 3
        + min(6, reliability.rm_rf_outside_tmp)
    )
    if risky > 0:
        deduct(min(12, risky), "Risky shell commands detected (force-push / --no-verify / rm -rf)")

    score = max(0, min(100, score))
    return score, _letter_grade(score), deductions


def build_audit_report(
    target_label: str,
    mode: str,
    days: Optional[int],
    since: Optional[str],
    instruction_files: List[InstructionFileReport],
    drift_warnings: List[str],
    rules: Sequence[ExtractedRule],
    sessions: Sequence[SessionEventSummary],
    redacted: bool = False,
) -> AuditReport:
    """Assemble the complete AuditReport."""
    reliability = aggregate_reliability(sessions)
    compliance = evaluate_rule_compliance(rules, sessions)
    hooks = generate_hook_suggestions(compliance, reliability)
    score, grade, deductions = compute_score(
        instruction_files=instruction_files,
        drift_warnings=drift_warnings,
        compliance=compliance,
        reliability=reliability,
    )
    return AuditReport(
        target_label="[redacted-project]" if redacted else target_label,
        mode=mode,
        days=days,
        since=since,
        score=score,
        grade=grade,
        score_deductions=deductions,
        instruction_files=instruction_files,
        drift_warnings=drift_warnings,
        rule_compliance=compliance,
        reliability=reliability,
        hook_suggestions=hooks,
        redacted=redacted,
    )
