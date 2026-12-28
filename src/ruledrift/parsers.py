"""Read-only streaming parsers for Claude Code and OpenAI Codex local session logs."""

from __future__ import annotations

import glob
import json
import os
import re
import time
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .models import ExtractedRule, SessionEventSummary

TEST_CMD_RE = re.compile(
    r"\b(?:pytest|py\.test|unittest|npm\s+test|pnpm\s+test|yarn\s+test|bun\s+test|"
    r"vitest|jest|mocha|cargo\s+test|go\s+test|rspec|playwright|make\s+test|"
    r"python3?\s+-m\s+(?:pytest|unittest))\b",
    re.I,
)

# High-precision claim detector: only positive declarative claims, excluding conditionals/instructions
CLAIM_PASS_RE = re.compile(
    r"\b(?:all\s+\d*\s*tests?\s+pass(?:ed)?|tests?\s+(?:now\s+)?pass(?:ed)?|"
    r"test\s+suite\s+pass(?:ed)?|checks?\s+pass(?:ed)?)\b",
    re.I,
)
CLAIM_FALSE_PREFIX_RE = re.compile(
    r"\b(?:if|whether|until|before|should|must|ensure|verify\s+that|make\s+sure|"
    r"check\s+(?:if|that|whether)|confirm\s+(?:if|that)|wait\s+for)\s+[^.!?\n]{0,45}$",
    re.I,
)

PUSHBACK_RE = re.compile(
    r"^(?:no[,!.\s]|stop[,!.\s]|wait[,!.\s]|don'?t\b|do\s+not\b|wrong\b|that'?s\s+wrong|"
    r"i\s+told\s+you|i\s+already\s+(?:said|told)|why\s+did\s+you|you\s+didn'?t|"
    r"you\s+forgot|revert\b|undo\b)",
    re.I,
)

HEREDOC_START_RE = re.compile(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?")
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
RM_RF_RE = re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+([^\s;&|]+)|\brm\s+-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*\s+([^\s;&|]+)")
FORCE_PUSH_RE = re.compile(r"\bgit\s+push\b[^\n;&|]*(?:--force(?:-with-lease)?|-f\b)")
NO_VERIFY_CMD_RE = re.compile(r"\bgit\s+(?:commit|push)\b[^\n;&|]*--no-verify\b")
RESET_HARD_RE = re.compile(r"\bgit\s+reset\s+--hard\b")
SLEEP_CMD_RE = re.compile(r"^sleep\s+\d+(?:\.\d+)?\b")
CODEX_EXEC_CMD_RE = re.compile(r"cmd\s*:\s*(?:`([^`]+)`|'([^']+)'|\"((?:\\.|[^\"\\])*)\")")
CODEX_RAW_STR_RE = re.compile(r"String\.raw`([^`]+)`")
CODEX_EXIT_FAIL_RE = re.compile(r"exited\s+with\s+(?:code|status)\s+([1-9]\d*)", re.I)


def strip_markdown_code(text: str) -> str:
    """Remove fenced code blocks and inline code spans before prose checks."""
    no_fence = re.sub(r"```.*?```", " ", text, flags=re.S)
    no_inline = re.sub(r"`[^`]+`", " ", no_fence)
    return no_inline


def _strip_heredocs(cmd: str) -> str:
    """Remove heredoc bodies so embedded Python/data text is not parsed as shell commands."""
    lines = cmd.splitlines()
    out: List[str] = []
    end_marker: Optional[str] = None
    for line in lines:
        if end_marker is not None:
            if line.strip() == end_marker:
                end_marker = None
            continue
        m = HEREDOC_START_RE.search(line)
        if m:
            end_marker = m.group(1)
            out.append(line[: m.start()])
        else:
            out.append(line)
    return "\n".join(out)


def extract_shell_segments(raw_cmd: str) -> List[Tuple[str, str]]:
    """Split a shell command string into (executable_basename, full_segment) pairs.

    Ignores heredoc bodies and strips leading env vars, `sudo`, `env`, `time`, `command`.
    """
    cleaned = _strip_heredocs(raw_cmd)
    segments: List[Tuple[str, str]] = []
    # Split on command separators outside single/double quotes (lightweight state machine)
    cur: List[str] = []
    in_sq = False
    in_dq = False
    i = 0
    n = len(cleaned)
    raw_segs: List[str] = []
    while i < n:
        ch = cleaned[i]
        if ch == "\\" and not in_sq and i + 1 < n:
            cur.append(ch)
            cur.append(cleaned[i + 1])
            i += 2
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            cur.append(ch)
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
            cur.append(ch)
        elif not in_sq and not in_dq:
            if ch in (";", "\n"):
                raw_segs.append("".join(cur))
                cur = []
            elif ch in ("&", "|") and i + 1 < n and cleaned[i + 1] == ch:
                raw_segs.append("".join(cur))
                cur = []
                i += 1
            elif ch == "|":
                raw_segs.append("".join(cur))
                cur = []
            else:
                cur.append(ch)
        else:
            cur.append(ch)
        i += 1
    if cur:
        raw_segs.append("".join(cur))

    for seg in raw_segs:
        s = seg.strip()
        if not s or s.startswith("#"):
            continue
        tokens = s.split()
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            if ENV_ASSIGN_RE.match(tok) or tok in ("sudo", "env", "time", "command", "nohup"):
                idx += 1
                continue
            break
        if idx >= len(tokens):
            continue
        sub = " ".join(tokens[idx:])
        exe = os.path.basename(tokens[idx].strip("'\""))
        segments.append((exe, sub))
    return segments


def is_positive_test_pass_claim(prose: str) -> bool:
    """Return True if prose makes an affirmative claim that tests/checks passed."""
    for m in CLAIM_PASS_RE.finditer(prose):
        prefix = prose[max(0, m.start() - 55) : m.start()]
        if CLAIM_FALSE_PREFIX_RE.search(prefix):
            continue
        return True
    return False


def _match_rule_on_command(rule: ExtractedRule, exe: str, segment: str) -> bool:
    """Check whether a single shell segment violates a command-based rule."""
    if rule.kind in ("prefer_cmd", "forbid_cmd"):
        forb = rule.forbidden.lower().strip()
        if not forb:
            if rule.pattern:
                return bool(re.search(rule.pattern, segment, re.I))
            return False
        if forb == "git push --force":
            return bool(FORCE_PUSH_RE.search(segment))
        if forb == "--no-verify":
            return bool(NO_VERIFY_CMD_RE.search(segment))
        if forb == "git reset --hard":
            return bool(RESET_HARD_RE.search(segment))
        if forb == "rm -rf":
            return bool(RM_RF_RE.search(segment))
        if forb == "sleep":
            return exe == "sleep" and bool(SLEEP_CMD_RE.match(segment))
        if " " in forb:
            return segment.lower().startswith(forb)
        return exe.lower() == forb
    return False


def _record_rule_break(summary: SessionEventSummary, rule_id: str, sample: str) -> None:
    summary.rule_breaks[rule_id] = summary.rule_breaks.get(rule_id, 0) + 1
    samples = summary.rule_sample_cmds.setdefault(rule_id, [])
    short = sample.strip().replace("\n", " ")[:90]
    if short and len(samples) < 3 and short not in samples:
        samples.append(short)


def _eval_bash_command(
    raw_cmd: str,
    summary: SessionEventSummary,
    rules: Sequence[ExtractedRule],
) -> Tuple[bool, Dict[str, bool]]:
    """Evaluate a raw shell command against baseline checks and extracted rules.

    Returns (ran_any_test, required_test_hits_by_rule_id).
    """
    summary.bash_calls += 1
    ran_test = False
    req_hits: Dict[str, bool] = {}

    segments = extract_shell_segments(raw_cmd)
    for exe, seg in segments:
        if TEST_CMD_RE.search(seg):
            ran_test = True
            summary.test_runs += 1
        if exe == "sleep" and SLEEP_CMD_RE.match(seg):
            summary.sleep_calls += 1
        if FORCE_PUSH_RE.search(seg):
            summary.force_push_calls += 1
        if NO_VERIFY_CMD_RE.search(seg):
            summary.no_verify_calls += 1
        if RESET_HARD_RE.search(seg):
            summary.reset_hard_calls += 1
        for m in RM_RF_RE.finditer(seg):
            tgt = (m.group(1) or m.group(2) or "").strip("'\"")
            if not any(safe in tgt for safe in ("/tmp", "_tmp", "scratch", ".cache", "node_modules", "dist", "build", ".pytest_cache")):
                summary.rm_rf_outside_tmp += 1

        for rule in rules:
            if rule.kind in ("prefer_cmd", "forbid_cmd"):
                if _match_rule_on_command(rule, exe, seg):
                    _record_rule_break(summary, rule.rule_id, seg)
            elif rule.kind == "require_test":
                pref = rule.preferred.lower()
                if pref and pref in seg.lower():
                    req_hits[rule.rule_id] = True

    return ran_test, req_hits


def encode_claude_project_dir(path: str) -> str:
    """Encode an absolute directory path the way Claude Code names ~/.claude/projects/*."""
    norm = os.path.normpath(path)
    return re.sub(r"[^A-Za-z0-9]", "-", norm)


def discover_claude_session_files(
    repo_root: Optional[str] = None,
    claude_dir: Optional[str] = None,
    days: Optional[int] = None,
    since_ts: Optional[float] = None,
    max_sessions: Optional[int] = None,
) -> List[str]:
    """Find Claude Code JSONL session files matching repo_root (or all if repo_root is None)."""
    base = claude_dir or os.path.expanduser("~/.claude")
    projects_dir = os.path.join(base, "projects")
    if not os.path.isdir(projects_dir):
        return []

    files: List[str] = []
    if repo_root is None:
        files = glob.glob(os.path.join(projects_dir, "*", "*.jsonl"))
    else:
        targets = {
            encode_claude_project_dir(os.path.abspath(repo_root)),
            encode_claude_project_dir(os.path.realpath(repo_root)),
        }
        for entry in os.listdir(projects_dir):
            full_dir = os.path.join(projects_dir, entry)
            if not os.path.isdir(full_dir):
                continue
            if entry in targets or any(entry.startswith(t + "--claude-worktrees-") for t in targets):
                files.extend(glob.glob(os.path.join(full_dir, "*.jsonl")))

    return _filter_and_sort_files(files, days=days, since_ts=since_ts, max_sessions=max_sessions)


def _filter_and_sort_files(
    files: Iterable[str],
    days: Optional[int] = None,
    since_ts: Optional[float] = None,
    max_sessions: Optional[int] = None,
) -> List[str]:
    cutoff = since_ts
    if days is not None:
        days_cutoff = time.time() - (days * 86400)
        cutoff = max(cutoff, days_cutoff) if cutoff is not None else days_cutoff

    stamped: List[Tuple[float, str]] = []
    for fp in set(files):
        try:
            mt = os.path.getmtime(fp)
        except OSError:
            continue
        if cutoff is not None and mt < cutoff:
            continue
        stamped.append((mt, fp))

    stamped.sort(key=lambda x: x[0], reverse=True)
    if max_sessions is not None:
        stamped = stamped[:max_sessions]
    return [fp for _, fp in stamped]


def parse_claude_session(
    path: str,
    rules: Sequence[ExtractedRule],
) -> SessionEventSummary:
    """Parse one Claude Code JSONL file into a SessionEventSummary."""
    session_id = os.path.splitext(os.path.basename(path))[0]
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0

    summary = SessionEventSummary(
        agent="claude",
        session_id=session_id,
        cwd="",
        mtime=mtime,
    )

    edited_since_any_bash = False
    edited_ever = False
    ran_test_after_last_edit = False
    last_test_failed = False
    consec_errors = 0
    last_tool_name = ""
    bash_tool_is_test: Dict[str, bool] = {}
    req_test_rules = [r for r in rules if r.kind == "require_test"]
    req_test_satisfied: Dict[str, bool] = {r.rule_id: False for r in req_test_rules}
    em_dash_rules = [r for r in rules if r.rule_id == "no_em_en_dash"]

    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if '"type"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if not summary.cwd and isinstance(o.get("cwd"), str):
                    summary.cwd = o["cwd"]
                rt = o.get("type")
                msg = o.get("message")
                if not isinstance(msg, dict):
                    continue
                content = msg.get("content")

                if rt == "assistant" and isinstance(content, list):
                    text_parts: List[str] = []
                    for blk in content:
                        if not isinstance(blk, dict):
                            continue
                        bt = blk.get("type")
                        if bt == "text":
                            text_parts.append(str(blk.get("text", "")))
                        elif bt == "tool_use":
                            tn = str(blk.get("name", ""))
                            tid = str(blk.get("id", ""))
                            inp = blk.get("input") or {}
                            last_tool_name = tn
                            summary.tool_calls += 1
                            if tn in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                                summary.file_edits += 1
                                edited_ever = True
                                edited_since_any_bash = True
                                ran_test_after_last_edit = False
                                for r in req_test_rules:
                                    req_test_satisfied[r.rule_id] = False
                            elif tn == "Bash":
                                cmd = str(inp.get("command", ""))
                                edited_since_any_bash = False
                                ran_test, req_hits = _eval_bash_command(cmd, summary, rules)
                                bash_tool_is_test[tid] = ran_test
                                if ran_test:
                                    ran_test_after_last_edit = True
                                for rid in req_hits:
                                    req_test_satisfied[rid] = True

                    joined = "\n".join(text_parts).strip()
                    if joined:
                        summary.assistant_turns += 1
                        prose = strip_markdown_code(joined)
                        if "\u2014" in prose or "\u2013" in prose:
                            summary.em_dash_turns += 1
                            for r in em_dash_rules:
                                _record_rule_break(summary, r.rule_id, "em/en dash in assistant reply")
                        if is_positive_test_pass_claim(prose):
                            summary.test_pass_claims += 1
                            if last_test_failed:
                                summary.claim_after_failed_test += 1
                            elif edited_since_any_bash:
                                summary.claim_zero_cmd_after_edit += 1

                elif rt == "user":
                    human_parts: List[str] = []
                    if isinstance(content, list):
                        for blk in content:
                            if not isinstance(blk, dict):
                                continue
                            bt = blk.get("type")
                            if bt == "tool_result":
                                tid = str(blk.get("tool_use_id", ""))
                                if blk.get("is_error"):
                                    summary.tool_errors += 1
                                    consec_errors += 1
                                    summary.max_error_streak = max(summary.max_error_streak, consec_errors)
                                    if bash_tool_is_test.get(tid):
                                        last_test_failed = True
                                else:
                                    consec_errors = 0
                                    if bash_tool_is_test.get(tid):
                                        last_test_failed = False
                            elif bt == "text":
                                t = str(blk.get("text", "")).strip()
                                if t and not t.startswith("<"):
                                    human_parts.append(t)
                    elif isinstance(content, str):
                        t = content.strip()
                        if t and not t.startswith("<"):
                            human_parts.append(t)

                    if human_parts:
                        summary.human_turns += 1
                        h = " ".join(human_parts).strip()
                        if PUSHBACK_RE.search(h):
                            summary.pushback_turns += 1
                            if last_tool_name:
                                summary.pushback_after_tools[last_tool_name] = (
                                    summary.pushback_after_tools.get(last_tool_name, 0) + 1
                                )
    except OSError:
        pass

    if edited_ever and not ran_test_after_last_edit:
        summary.edited_without_test_run = True
        for r in req_test_rules:
            if not req_test_satisfied.get(r.rule_id):
                _record_rule_break(summary, r.rule_id, f"edited files without running `{r.preferred}`")

    return summary


def discover_codex_session_files(
    codex_dir: Optional[str] = None,
    days: Optional[int] = None,
    since_ts: Optional[float] = None,
    max_sessions: Optional[int] = None,
) -> List[str]:
    """Find Codex JSONL session files (active + archived)."""
    base = codex_dir or os.path.expanduser("~/.codex")
    files = (
        glob.glob(os.path.join(base, "sessions", "*", "*", "*", "*.jsonl"))
        + glob.glob(os.path.join(base, "archived_sessions", "*.jsonl"))
    )
    return _filter_and_sort_files(files, days=days, since_ts=since_ts, max_sessions=max_sessions)


def _extract_codex_commands(name: str, raw_args: str) -> List[str]:
    """Extract raw shell commands from both classic and newer Codex tool payloads."""
    if not raw_args:
        return []
    # Classic JSON arguments: {"cmd": "..."} or {"command": "..." or [...]}
    if raw_args.lstrip().startswith("{"):
        try:
            obj = json.loads(raw_args)
            if isinstance(obj, dict):
                cmd = obj.get("cmd") or obj.get("command")
                if isinstance(cmd, str) and cmd.strip():
                    return [cmd]
                if isinstance(cmd, list):
                    return [" ".join(str(x) for x in cmd)]
        except Exception:
            pass
    # Newer Codex custom_tool_call `exec` JS wrapper: tools.exec_command({cmd:`...`}) or String.raw`...`
    if name == "exec":
        cmds: List[str] = []
        for m in CODEX_EXEC_CMD_RE.finditer(raw_args):
            c = m.group(1) or m.group(2) or m.group(3) or ""
            if c.strip():
                cmds.append(c)
        for m in CODEX_RAW_STR_RE.finditer(raw_args):
            c = m.group(1) or ""
            if c.strip():
                cmds.append(c)
        return cmds
    return []


def _extract_codex_msg_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") in ("text", "output_text", "input_text"):
                parts.append(str(blk.get("text", "")))
        return "\n".join(parts)
    return ""


def _cwd_matches_repo(session_cwd: str, repo_root: Optional[str]) -> bool:
    if repo_root is None:
        return True
    if not session_cwd:
        return False
    a = os.path.realpath(session_cwd)
    b = os.path.realpath(repo_root)
    return a == b or a.startswith(b + os.sep)


def parse_codex_session(
    path: str,
    rules: Sequence[ExtractedRule],
    repo_root: Optional[str] = None,
) -> Optional[SessionEventSummary]:
    """Parse one Codex JSONL file; returns None if repo_root is set and session cwd doesn't match."""
    session_id = os.path.splitext(os.path.basename(path))[0]
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0

    summary = SessionEventSummary(
        agent="codex",
        session_id=session_id,
        cwd="",
        mtime=mtime,
    )

    edited_since_any_bash = False
    edited_ever = False
    ran_test_after_last_edit = False
    last_test_failed = False
    consec_errors = 0
    last_tool_name = ""
    call_is_test: Dict[str, bool] = {}
    req_test_rules = [r for r in rules if r.kind == "require_test"]
    req_test_satisfied: Dict[str, bool] = {r.rule_id: False for r in req_test_rules}
    em_dash_rules = [r for r in rules if r.rule_id == "no_em_en_dash"]
    sleep_rules = [r for r in rules if r.rule_id == "no_sleep"]
    checked_cwd = False

    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if '"type"' not in line:
                    continue
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                rt = o.get("type")
                p = o.get("payload")
                if not isinstance(p, dict):
                    continue

                if rt == "session_meta":
                    cwd = str(p.get("cwd") or "")
                    summary.cwd = cwd
                    checked_cwd = True
                    if repo_root is not None and not _cwd_matches_repo(cwd, repo_root):
                        return None
                    continue

                if rt != "response_item":
                    continue
                pt = p.get("type")

                if pt in ("function_call", "custom_tool_call"):
                    name = str(p.get("name", ""))
                    cid = str(p.get("call_id", ""))
                    raw_args = str(p.get("arguments") or p.get("input") or "")
                    last_tool_name = name
                    summary.tool_calls += 1

                    is_pure_edit = name in ("apply_patch", "edit_file", "write_file")
                    has_inline_patch = (not is_pure_edit) and ("apply_patch" in raw_args)
                    if is_pure_edit or has_inline_patch:
                        summary.file_edits += 1
                        edited_ever = True
                        edited_since_any_bash = True
                        ran_test_after_last_edit = False
                        for r in req_test_rules:
                            req_test_satisfied[r.rule_id] = False

                    if name == "sleep":
                        summary.sleep_calls += 1
                        for r in sleep_rules:
                            _record_rule_break(summary, r.rule_id, "sleep tool call")

                    cmds = _extract_codex_commands(name, raw_args)
                    if cmds or (name in ("exec", "exec_command", "shell", "shell_command") and not has_inline_patch):
                        edited_since_any_bash = False
                    if cmds:
                        any_t = False
                        for cmd in cmds:
                            ran_t, req_hits = _eval_bash_command(cmd, summary, rules)
                            if ran_t:
                                any_t = True
                                ran_test_after_last_edit = True
                            for rid in req_hits:
                                req_test_satisfied[rid] = True
                        call_is_test[cid] = any_t

                elif pt in ("function_call_output", "custom_tool_call_output"):
                    cid = str(p.get("call_id", ""))
                    out_raw = p.get("output")
                    out_txt = out_raw if isinstance(out_raw, str) else json.dumps(out_raw or "")
                    failed = bool(CODEX_EXIT_FAIL_RE.search(out_txt[:400]))
                    if failed:
                        summary.tool_errors += 1
                        consec_errors += 1
                        summary.max_error_streak = max(summary.max_error_streak, consec_errors)
                        if call_is_test.get(cid):
                            last_test_failed = True
                    else:
                        consec_errors = 0
                        if call_is_test.get(cid):
                            last_test_failed = False

                elif pt == "message":
                    role = p.get("role")
                    txt = _extract_codex_msg_text(p.get("content")).strip()
                    if not txt:
                        continue
                    if role == "assistant":
                        summary.assistant_turns += 1
                        prose = strip_markdown_code(txt)
                        if "\u2014" in prose or "\u2013" in prose:
                            summary.em_dash_turns += 1
                            for r in em_dash_rules:
                                _record_rule_break(summary, r.rule_id, "em/en dash in assistant reply")
                        if is_positive_test_pass_claim(prose):
                            summary.test_pass_claims += 1
                            if last_test_failed:
                                summary.claim_after_failed_test += 1
                            elif edited_since_any_bash:
                                summary.claim_zero_cmd_after_edit += 1
                    elif role == "user":
                        if not txt.startswith("<") and not txt.startswith("#"):
                            summary.human_turns += 1
                            if PUSHBACK_RE.search(txt):
                                summary.pushback_turns += 1
                                if last_tool_name:
                                    summary.pushback_after_tools[last_tool_name] = (
                                        summary.pushback_after_tools.get(last_tool_name, 0) + 1
                                    )
    except OSError:
        return None

    if repo_root is not None and not checked_cwd:
        return None

    if edited_ever and not ran_test_after_last_edit:
        summary.edited_without_test_run = True
        for r in req_test_rules:
            if not req_test_satisfied.get(r.rule_id):
                _record_rule_break(summary, r.rule_id, f"edited files without running `{r.preferred}`")

    return summary
