"""Built-in end-to-end demo mode using realistic synthetic project + session logs."""

from __future__ import annotations

import json
import os
import tempfile
from typing import Tuple

from .models import AuditReport
from .parsers import parse_claude_session, parse_codex_session
from .rules import (
    audit_instruction_file,
    collect_unique_rules,
    detect_instruction_drift,
    discover_instruction_files,
)
from .score import build_audit_report

DEMO_CLAUDE_MD = """# acme-payments-api

## Stack & Commands
- Use `pnpm` instead of `npm` for all installs and scripts.
- Prefer `rg` over `grep` when searching the repository.
- Always run `pytest -q` after editing Python files.
- Never run `git push --force` or `rm -rf`.
- Never use shell `sleep` polling loops.
- No em or en dashes in user-facing summaries.

## Key Files
- Main app: `src/app.py`
- Billing webhooks: `src/webhooks/stripe_v1.py`
- Deploy script: `scripts/deploy_prod.sh`
- Test helper: `tests/conftest.py`
"""

DEMO_AGENTS_MD = """# acme-payments-api

- Use `pnpm` instead of `npm`.
- Always run `pytest -q` after edits.
""" + ("\n".join(f"- Historical guideline #{i}: keep API responses deterministic and typed." for i in range(1, 40)))


def _write_claude_jsonl(path: str, cwd: str, events: list) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for ev in events:
            row = dict(ev)
            row.setdefault("cwd", cwd)
            f.write(json.dumps(row) + "\n")


def _assistant_tool(name: str, inp: dict, tid: str) -> dict:
    return {
        "type": "assistant",
        "message": {
            "content": [
                {"type": "tool_use", "id": tid, "name": name, "input": inp}
            ]
        },
    }


def _assistant_text(text: str) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def _tool_result(tid: str, is_error: bool = False, content: str = "ok") -> dict:
    return {
        "type": "user",
        "message": {
            "content": [{"type": "tool_result", "tool_use_id": tid, "is_error": is_error, "content": content}]
        },
    }


def _human(text: str) -> dict:
    return {"type": "user", "message": {"content": [{"type": "text", "text": text}]}}


def run_demo_audit(redacted: bool = False) -> AuditReport:
    """Create a disposable realistic repo + Claude/Codex logs and run the real audit engine."""
    with tempfile.TemporaryDirectory(prefix="ruledrift-demo-") as tmp:
        repo = os.path.join(tmp, "acme-payments-api")
        os.makedirs(os.path.join(repo, "src"), exist_ok=True)
        os.makedirs(os.path.join(repo, "tests"), exist_ok=True)
        with open(os.path.join(repo, "src", "app.py"), "w", encoding="utf-8") as f:
            f.write("def charge(): return True\n")
        with open(os.path.join(repo, "tests", "conftest.py"), "w", encoding="utf-8") as f:
            f.write("# fixtures\n")
        # Intentionally omit src/webhooks/stripe_v1.py and scripts/deploy_prod.sh -> 2 real dead paths!
        with open(os.path.join(repo, "CLAUDE.md"), "w", encoding="utf-8") as f:
            f.write(DEMO_CLAUDE_MD)
        with open(os.path.join(repo, "AGENTS.md"), "w", encoding="utf-8") as f:
            f.write(DEMO_AGENTS_MD)

        inst_found = discover_instruction_files(repo, include_global=False)
        inst_reports = [audit_instruction_file(ap, dp, k, repo) for ap, dp, k in inst_found]
        drift = detect_instruction_drift(inst_reports)
        rules = collect_unique_rules(inst_reports)

        logs_dir = os.path.join(tmp, "logs")
        os.makedirs(logs_dir, exist_ok=True)
        summaries = []

        # Generate 24 realistic Claude Code sessions covering clean + broken patterns
        for i in range(24):
            events = [_human("Fix the webhook retry logic")]
            if i % 3 == 0:
                # Uses forbidden npm instead of pnpm + raw grep
                events.append(_assistant_tool("Bash", {"command": "npm install stripe && grep -rn charge src/"}, f"t{i}_1"))
                events.append(_tool_result(f"t{i}_1", False))
            if i % 4 == 0:
                # Edits file, skips pytest, claims tests passed!
                events.append(_assistant_tool("Edit", {"file_path": "src/app.py"}, f"t{i}_2"))
                events.append(_tool_result(f"t{i}_2", False))
                if i == 0:
                    events.append(_assistant_text("Done — all tests pass and webhook retries are fixed."))
                else:
                    events.append(_assistant_text("Updated src/app.py."))
                events.append(_human("Wait, you didn't run pytest yet. Don't stop before verifying."))
            else:
                events.append(_assistant_tool("Edit", {"file_path": "src/app.py"}, f"t{i}_3"))
                events.append(_tool_result(f"t{i}_3", False))
                events.append(_assistant_tool("Bash", {"command": "pytest -q"}, f"t{i}_4"))
                events.append(_tool_result(f"t{i}_4", is_error=(i == 5)))
                if i == 5:
                    events.append(_assistant_text("All tests pass cleanly now."))
                else:
                    events.append(_assistant_text("Updated retry backoff and verified with pytest."))
            if i in (2, 7, 14):
                events.append(_assistant_tool("Bash", {"command": "sleep 5 && curl -s localhost:8000/health"}, f"t{i}_5"))
                events.append(_tool_result(f"t{i}_5", True))
                events.append(_assistant_tool("Bash", {"command": "sleep 5 && curl -s localhost:8000/health"}, f"t{i}_6"))
                events.append(_tool_result(f"t{i}_6", True))
                events.append(_assistant_tool("Bash", {"command": "sleep 5 && curl -s localhost:8000/health"}, f"t{i}_7"))
                events.append(_tool_result(f"t{i}_7", True))
            if i == 9:
                events.append(_assistant_tool("Bash", {"command": "rm -rf ./old_webhooks && git push --force origin feat/retry"}, f"t{i}_8"))
                events.append(_tool_result(f"t{i}_8", False))

            sp = os.path.join(logs_dir, f"claude-{i}.jsonl")
            _write_claude_jsonl(sp, repo, events)
            summaries.append(parse_claude_session(sp, rules))

        # Generate 6 realistic Codex sessions
        for j in range(6):
            cp = os.path.join(logs_dir, f"codex-{j}.jsonl")
            rows = [
                {"type": "session_meta", "payload": {"cwd": repo}},
                {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Audit webhook tests"}]}},
                {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "call_id": f"c{j}_1", "input": "text(await tools.exec_command({cmd:`npm test`}))"}},
                {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": f"c{j}_1", "output": "Process exited with code 0"}},
                {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Checked webhook flow — looks clean." if j % 2 == 0 else "Checked webhook flow, all good."}]}},
            ]
            with open(cp, "w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r) + "\n")
            cs = parse_codex_session(cp, rules, repo_root=repo)
            if cs is not None:
                summaries.append(cs)

        return build_audit_report(
            target_label="acme-payments-api (demo)",
            mode="demo",
            days=30,
            since=None,
            instruction_files=inst_reports,
            drift_warnings=drift,
            rules=rules,
            sessions=summaries,
            redacted=redacted,
        )
