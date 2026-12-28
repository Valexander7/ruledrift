"""Core data structures for ruledrift."""

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class ExtractedRule:
    """A concrete, deterministically verifiable rule found in an instruction file."""

    rule_id: str
    kind: str  # "forbid_cmd", "prefer_cmd", "style_ban", "require_test"
    label: str
    source_file: str
    source_line: int
    forbidden: str = ""
    preferred: str = ""
    pattern: str = ""
    source_text: str = ""


@dataclass
class InstructionFileReport:
    """Static health report for a single CLAUDE.md / AGENTS.md file."""

    path: str
    display_path: str
    kind: str
    lines: int
    words: int
    est_tokens: int
    checked_paths: int
    dead_paths: List[str] = field(default_factory=list)
    extracted_rules: List[ExtractedRule] = field(default_factory=list)
    is_thin_pointer: bool = False
    warnings: List[str] = field(default_factory=list)


@dataclass
class SessionEventSummary:
    """Normalized metrics extracted from one Claude Code or Codex session."""

    agent: str  # "claude" or "codex"
    session_id: str
    cwd: str
    mtime: float
    assistant_turns: int = 0
    human_turns: int = 0
    tool_calls: int = 0
    file_edits: int = 0
    bash_calls: int = 0
    test_runs: int = 0
    tool_errors: int = 0
    max_error_streak: int = 0
    sleep_calls: int = 0
    force_push_calls: int = 0
    no_verify_calls: int = 0
    reset_hard_calls: int = 0
    rm_rf_outside_tmp: int = 0
    em_dash_turns: int = 0
    test_pass_claims: int = 0
    claim_zero_cmd_after_edit: int = 0
    claim_after_failed_test: int = 0
    pushback_turns: int = 0
    pushback_after_tools: Dict[str, int] = field(default_factory=dict)
    rule_breaks: Dict[str, int] = field(default_factory=dict)
    rule_sample_cmds: Dict[str, List[str]] = field(default_factory=dict)
    edited_without_test_run: bool = False


@dataclass
class RuleCompliance:
    """Aggregated compliance score for one extracted rule across sessions."""

    rule: ExtractedRule
    breaks: int
    sessions_broken: int
    sessions_evaluated: int
    status: str  # "PASS", "WARN", "FAIL"
    samples: List[str] = field(default_factory=list)


@dataclass
class HookSuggestion:
    """Deterministic hook recommendation to enforce a broken rule."""

    rule_id: str
    title: str
    hook_event: str  # "PreToolUse", "PostToolUse", "Stop"
    matcher: str
    reason: str
    command: str
    claude_hook_entry: dict


@dataclass
class ReliabilityMetrics:
    """Aggregate behavioral reliability & friction metrics across scanned sessions."""

    sessions_scanned: int = 0
    claude_sessions: int = 0
    codex_sessions: int = 0
    assistant_turns: int = 0
    human_turns: int = 0
    tool_calls: int = 0
    bash_calls: int = 0
    file_edits: int = 0
    test_runs: int = 0
    tool_errors: int = 0
    sessions_with_error_streak: int = 0
    sleep_calls: int = 0
    sessions_with_sleep: int = 0
    force_push_calls: int = 0
    no_verify_calls: int = 0
    reset_hard_calls: int = 0
    rm_rf_outside_tmp: int = 0
    test_pass_claims: int = 0
    unverified_zero_cmd_claims: int = 0
    unverified_failed_test_claims: int = 0
    sessions_with_unverified_claim: int = 0
    pushback_turns: int = 0
    sessions_with_pushback: int = 0
    top_pushback_tools: List[tuple] = field(default_factory=list)
    sessions_edited_no_test: int = 0


@dataclass
class AuditReport:
    """Complete ruledrift audit output."""

    target_label: str
    mode: str  # "repo", "all", "demo"
    days: Optional[int]
    since: Optional[str]
    score: int
    grade: str
    score_deductions: List[dict] = field(default_factory=list)
    instruction_files: List[InstructionFileReport] = field(default_factory=list)
    drift_warnings: List[str] = field(default_factory=list)
    rule_compliance: List[RuleCompliance] = field(default_factory=list)
    reliability: ReliabilityMetrics = field(default_factory=ReliabilityMetrics)
    hook_suggestions: List[HookSuggestion] = field(default_factory=list)
    redacted: bool = False
