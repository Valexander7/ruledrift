"""Generate deterministic Claude Code hooks (.claude/settings.json) for broken rules."""

from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Sequence

from .models import HookSuggestion, ReliabilityMetrics, RuleCompliance


def _py_bash_guard(check_expr: str, block_msg: str) -> str:
    """Build a clean single-quoted Python PreToolUse command hook (exit 2 blocks tool call)."""
    safe_msg = block_msg.replace("\\", "\\\\").replace('"', '\\"').replace("'", "")
    script = (
        'import json,re,sys;'
        'c=(json.load(sys.stdin).get("tool_input") or {}).get("command","");'
        f'sys.exit(2) if ({check_expr}) and not print("{safe_msg}",file=sys.stderr) else None'
    )
    return f"python3 -c '{script}'"


def generate_hook_suggestions(
    compliance: Sequence[RuleCompliance],
    reliability: ReliabilityMetrics,
) -> List[HookSuggestion]:
    """Produce deterministic Claude Code hooks for violated rules and high-risk behaviors."""
    suggestions: List[HookSuggestion] = []
    seen_ids = set()

    for rc in sorted(compliance, key=lambda x: x.breaks, reverse=True):
        if rc.breaks <= 0:
            continue
        r = rc.rule
        if r.rule_id in seen_ids:
            continue

        if r.kind in ("prefer_cmd", "forbid_cmd"):
            forb = r.forbidden.lower().strip()
            pref = r.preferred.lower().strip()
            if forb == "git push --force":
                expr = r're.search(r"\bgit\s+push\b[^\n]*(?:--force|-f\b)",c)'
                msg = "Blocked by ruledrift: never run git push --force."
            elif forb == "--no-verify":
                expr = r're.search(r"\bgit\s+(?:commit|push)\b[^\n]*--no-verify\b",c)'
                msg = "Blocked by ruledrift: do not bypass hooks with --no-verify."
            elif forb == "git reset --hard":
                expr = r're.search(r"\bgit\s+reset\s+--hard\b",c)'
                msg = "Blocked by ruledrift: never run git reset --hard."
            elif forb == "rm -rf":
                expr = r're.search(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f",c) and "/tmp" not in c'
                msg = "Blocked by ruledrift: rm -rf outside /tmp requires explicit approval."
            elif forb == "sleep":
                expr = r're.search(r"(?:^|[;&|]\s*)sleep\s+\d+",c)'
                msg = "Blocked by ruledrift: do not poll with shell sleep loops."
            elif forb:
                escaped = re.escape(forb).replace('"', '\\"').replace("'", "")
                expr = f're.search(r"(?:^|[;&|]\\s*){escaped}\\b",c)'
                if pref:
                    msg = f"Blocked by ruledrift: use {pref} instead of {forb}."
                else:
                    msg = f"Blocked by ruledrift: {forb} is forbidden by project rules."
            else:
                continue

            cmd_str = _py_bash_guard(expr, msg)
            entry = {
                "matcher": "Bash",
                "hooks": [{"type": "command", "command": cmd_str}],
            }
            suggestions.append(
                HookSuggestion(
                    rule_id=r.rule_id,
                    title=f"Block `{forb}` in Bash",
                    hook_event="PreToolUse",
                    matcher="Bash",
                    reason=f"Rule broken {rc.breaks}x across {rc.sessions_broken} session(s)",
                    command=cmd_str,
                    claude_hook_entry=entry,
                )
            )
            seen_ids.add(r.rule_id)

        elif r.kind == "require_test" and r.preferred:
            test_cmd = r.preferred
            entry = {
                "matcher": "",
                "hooks": [{"type": "command", "command": test_cmd}],
            }
            suggestions.append(
                HookSuggestion(
                    rule_id=r.rule_id,
                    title=f"Run `{test_cmd}` before agent stops",
                    hook_event="Stop",
                    matcher="",
                    reason=f"Skipped in {rc.sessions_broken} editing session(s)",
                    command=test_cmd,
                    claude_hook_entry=entry,
                )
            )
            seen_ids.add(r.rule_id)

    # Baseline safety hooks when logs show risky habits even without explicit rules
    if reliability.force_push_calls > 0 and "no_force_push" not in seen_ids:
        cmd_str = _py_bash_guard(
            r're.search(r"\bgit\s+push\b[^\n]*(?:--force|-f\b)",c)',
            "Blocked by ruledrift: never run git push --force.",
        )
        suggestions.append(
            HookSuggestion(
                rule_id="no_force_push",
                title="Block `git push --force` in Bash",
                hook_event="PreToolUse",
                matcher="Bash",
                reason=f"Detected {reliability.force_push_calls} force-push command(s) in logs",
                command=cmd_str,
                claude_hook_entry={"matcher": "Bash", "hooks": [{"type": "command", "command": cmd_str}]},
            )
        )
        seen_ids.add("no_force_push")

    if reliability.rm_rf_outside_tmp > 0 and "no_rm_rf" not in seen_ids:
        cmd_str = _py_bash_guard(
            r're.search(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f",c) and "/tmp" not in c',
            "Blocked by ruledrift: rm -rf outside /tmp is blocked.",
        )
        suggestions.append(
            HookSuggestion(
                rule_id="no_rm_rf",
                title="Guard `rm -rf` outside /tmp",
                hook_event="PreToolUse",
                matcher="Bash",
                reason=f"Detected {reliability.rm_rf_outside_tmp} `rm -rf` call(s) outside temp dirs",
                command=cmd_str,
                claude_hook_entry={"matcher": "Bash", "hooks": [{"type": "command", "command": cmd_str}]},
            )
        )
        seen_ids.add("no_rm_rf")

    if reliability.sleep_calls >= 5 and "no_sleep" not in seen_ids:
        cmd_str = _py_bash_guard(
            r're.search(r"(?:^|[;&|]\s*)sleep\s+\d+",c)',
            "Blocked by ruledrift: avoid shell sleep polling loops.",
        )
        suggestions.append(
            HookSuggestion(
                rule_id="no_sleep",
                title="Block shell `sleep` polling loops",
                hook_event="PreToolUse",
                matcher="Bash",
                reason=f"Detected {reliability.sleep_calls} shell sleep call(s) across {reliability.sessions_with_sleep} session(s)",
                command=cmd_str,
                claude_hook_entry={"matcher": "Bash", "hooks": [{"type": "command", "command": cmd_str}]},
            )
        )
        seen_ids.add("no_sleep")

    return suggestions


def build_claude_settings_snippet(suggestions: Sequence[HookSuggestion]) -> Dict[str, object]:
    """Assemble suggestions into a valid .claude/settings.json hooks block."""
    hooks_obj: Dict[str, List[dict]] = {}
    for s in suggestions:
        hooks_obj.setdefault(s.hook_event, []).append(s.claude_hook_entry)
    return {"hooks": hooks_obj}


def merge_hooks_into_settings(settings_path: str, suggestions: Sequence[HookSuggestion]) -> Dict[str, object]:
    """Merge generated hooks into an existing .claude/settings.json without clobbering user hooks."""
    existing: dict = {}
    if os.path.isfile(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                existing = json.loads(f.read())
            if not isinstance(existing, dict):
                existing = {}
        except Exception:
            existing = {}

    hooks = existing.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        hooks = {}
        existing["hooks"] = hooks

    added = 0
    for s in suggestions:
        event_list = hooks.setdefault(s.hook_event, [])
        if not isinstance(event_list, list):
            event_list = []
            hooks[s.hook_event] = event_list
        already = any(
            isinstance(item, dict)
            and any(
                isinstance(h, dict) and h.get("command") == s.command
                for h in item.get("hooks", [])
            )
            for item in event_list
        )
        if not already:
            event_list.append(s.claude_hook_entry)
            added += 1

    os.makedirs(os.path.dirname(settings_path), exist_ok=True)
    tmp_path = settings_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2)
        f.write("\n")
    os.replace(tmp_path, settings_path)
    return {"path": settings_path, "added": added, "total_suggestions": len(suggestions)}
