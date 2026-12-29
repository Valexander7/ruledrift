"""Unit and integration tests for ruledrift."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout

from ruledrift import cli
from ruledrift.demo import run_demo_audit
from ruledrift.hooks import build_claude_settings_snippet, merge_hooks_into_settings
from ruledrift.parsers import (
    extract_shell_segments,
    is_positive_test_pass_claim,
    parse_claude_session,
    parse_codex_session,
    strip_markdown_code,
)
from ruledrift.render import render_terminal_report, report_to_json
from ruledrift.rules import (
    audit_instruction_file,
    collect_unique_rules,
    detect_instruction_drift,
    discover_instruction_files,
    load_custom_rules,
)


class TestShellAndTextHelpers(unittest.TestCase):
    def test_extract_shell_segments_chains_and_heredoc(self):
        cmd = (
            "cd /tmp/repo && FOO=1 pnpm test; "
            "python3 - <<'EOF'\n"
            "npm install should_not_match\n"
            "rm -rf /should/not/match\n"
            "EOF\n"
            "grep -rn foo src/ | head -n 5"
        )
        segs = extract_shell_segments(cmd)
        exes = [e for e, _ in segs]
        self.assertEqual(exes, ["cd", "pnpm", "python3", "grep", "head"])

    def test_positive_vs_conditional_test_claims(self):
        self.assertTrue(is_positive_test_pass_claim("All 42 tests passed cleanly."))
        self.assertTrue(is_positive_test_pass_claim("Done, tests pass."))
        self.assertFalse(is_positive_test_pass_claim("Please make sure all tests pass before merging."))
        self.assertFalse(is_positive_test_pass_claim("Check if tests pass on CI."))
        self.assertFalse(is_positive_test_pass_claim("Ensure the test suite passes."))

    def test_strip_markdown_code_excludes_em_dash_in_code(self):
        txt = "Use `a — b` or:\n```\nfoo — bar\n```\nNormal text."
        prose = strip_markdown_code(txt)
        self.assertNotIn("\u2014", prose)


class TestRuleExtractionAndStaticAudit(unittest.TestCase):
    def test_dead_paths_and_rule_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "src"))
            with open(os.path.join(tmp, "src", "ok.py"), "w", encoding="utf-8") as f:
                f.write("x = 1\n")

            claude_md = os.path.join(tmp, "CLAUDE.md")
            with open(claude_md, "w", encoding="utf-8") as f:
                f.write(
                    "# Demo\n"
                    "- Use `pnpm` instead of `npm`.\n"
                    "- Prefer `rg` over `grep`.\n"
                    "- Never run `git push --force`.\n"
                    "- Never use shell `sleep` timers.\n"
                    "- No em or en dashes in replies.\n"
                    "- Always run `pytest -q` after edits.\n"
                    "- Real file: `src/ok.py`, missing file: `src/missing.py`.\n"
                    "- Ignore placeholder: `path/to/example.py`.\n"
                    "```\n`src/inside_codeblock.py`\n```\n"
                )

            rep = audit_instruction_file(claude_md, "CLAUDE.md", "CLAUDE.md", tmp)
            self.assertEqual(rep.dead_paths, ["src/missing.py"])
            rule_ids = {r.rule_id for r in rep.extracted_rules}
            self.assertIn("prefer_pnpm_over_npm", rule_ids)
            self.assertIn("prefer_rg_over_grep", rule_ids)
            self.assertIn("no_force_push", rule_ids)
            self.assertIn("no_sleep", rule_ids)
            self.assertIn("no_em_en_dash", rule_ids)
            self.assertIn("require_test_pytest_q", rule_ids)

    def test_thin_pointer_does_not_trigger_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "CLAUDE.md"), "w", encoding="utf-8") as f:
                f.write("@AGENTS.md\n")
            with open(os.path.join(tmp, "AGENTS.md"), "w", encoding="utf-8") as f:
                f.write("\n".join(f"- rule {i}" for i in range(40)) + "\n")
            found = discover_instruction_files(tmp)
            reps = [audit_instruction_file(a, d, k, tmp) for a, d, k in found]
            self.assertEqual(detect_instruction_drift(reps), [])

    def test_real_drift_between_claude_and_agents(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "CLAUDE.md"), "w", encoding="utf-8") as f:
                f.write("\n".join(f"- claude rule {i}" for i in range(15)) + "\n")
            with open(os.path.join(tmp, "AGENTS.md"), "w", encoding="utf-8") as f:
                f.write("\n".join(f"- agents rule {i}" for i in range(45)) + "\n")
            found = discover_instruction_files(tmp)
            reps = [audit_instruction_file(a, d, k, tmp) for a, d, k in found]
            self.assertEqual(len(detect_instruction_drift(reps)), 1)

    def test_custom_rules_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, ".ruledrift.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {"rules": [{"id": "no_yarn", "kind": "forbid_cmd", "label": "No yarn", "forbidden": "yarn"}]},
                    f,
                )
            rules = load_custom_rules(tmp)
            self.assertEqual(len(rules), 1)
            self.assertEqual(rules[0].rule_id, "no_yarn")


class TestParsersAndFalsePositiveGuards(unittest.TestCase):
    def test_claude_session_precision(self):
        with tempfile.TemporaryDirectory() as tmp:
            md = os.path.join(tmp, "CLAUDE.md")
            with open(md, "w", encoding="utf-8") as f:
                f.write("- Use `pnpm` instead of `npm`.\n- No em or en dashes.\n- Always run `pytest -q`.\n")
            rules = collect_unique_rules([audit_instruction_file(md, "CLAUDE.md", "CLAUDE.md", tmp)])

            # Session 1: edits file, runs custom bash check (no false positive on zero-cmd!), no em-dash
            s1_path = os.path.join(tmp, "s1.jsonl")
            rows1 = [
                {"type": "assistant", "cwd": tmp, "message": {"content": [{"type": "tool_use", "id": "1", "name": "Edit", "input": {"file_path": "a.py"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "1", "is_error": False}]}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "2", "name": "Bash", "input": {"command": "cd /repo && pytest -q"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "2", "is_error": False}]}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "All tests passed."}]}},
            ]
            with open(s1_path, "w", encoding="utf-8") as f:
                for r in rows1:
                    f.write(json.dumps(r) + "\n")
            res1 = parse_claude_session(s1_path, rules)
            self.assertEqual(res1.claim_zero_cmd_after_edit, 0)
            self.assertEqual(res1.claim_after_failed_test, 0)
            self.assertEqual(res1.rule_breaks, {})

            # Session 2: edits file, runs ZERO bash, claims tests pass, uses em dash, then runs npm & fails 3x
            s2_path = os.path.join(tmp, "s2.jsonl")
            rows2 = [
                {"type": "assistant", "cwd": tmp, "message": {"content": [{"type": "tool_use", "id": "1", "name": "Edit", "input": {"file_path": "a.py"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "1", "is_error": False}]}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "Done — all tests pass!"}]}},
                {"type": "user", "message": {"content": [{"type": "text", "text": "No, you didn't run tests!"}]}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "2", "name": "Bash", "input": {"command": "npm install foo"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "2", "is_error": True}]}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "3", "name": "Bash", "input": {"command": "pytest -q"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "3", "is_error": True}]}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "4", "name": "Bash", "input": {"command": "pytest -q"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "4", "is_error": True}]}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "All tests pass now."}]}},
            ]
            with open(s2_path, "w", encoding="utf-8") as f:
                for r in rows2:
                    f.write(json.dumps(r) + "\n")
            res2 = parse_claude_session(s2_path, rules)
            self.assertEqual(res2.claim_zero_cmd_after_edit, 1)
            self.assertEqual(res2.claim_after_failed_test, 1)
            self.assertEqual(res2.em_dash_turns, 1)
            self.assertEqual(res2.pushback_turns, 1)
            self.assertEqual(res2.max_error_streak, 3)
            self.assertEqual(res2.rule_breaks.get("prefer_pnpm_over_npm"), 1)
            self.assertEqual(res2.rule_breaks.get("no_em_en_dash"), 1)

    def test_codex_wrapped_and_classic_formats(self):
        with tempfile.TemporaryDirectory() as tmp:
            md = os.path.join(tmp, "AGENTS.md")
            with open(md, "w", encoding="utf-8") as f:
                f.write("- Use `uv` instead of `pip`.\n")
            rules = collect_unique_rules([audit_instruction_file(md, "AGENTS.md", "AGENTS.md", tmp)])

            xp = os.path.join(tmp, "codex.jsonl")
            rows = [
                {"type": "session_meta", "payload": {"cwd": tmp}},
                {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "c1", "input": "text(await tools.exec_command({cmd:`pip install requests`}))"}},
                {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "c1", "output": "Process exited with code 1"}},
                {"type": "response_item", "payload": {"type": "function_call", "name": "shell", "call_id": "c2", "arguments": json.dumps({"command": ["pip", "list"]})}},
                {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c2", "output": "Process exited with code 0"}},
            ]
            with open(xp, "w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r) + "\n")

            res = parse_codex_session(xp, rules, repo_root=tmp)
            self.assertIsNotNone(res)
            self.assertEqual(res.rule_breaks.get("prefer_uv_over_pip"), 2)
            self.assertEqual(res.tool_errors, 1)

            # Non-matching repo root returns None
            self.assertIsNone(parse_codex_session(xp, rules, repo_root="/nonexistent/other/repo"))


class TestDemoHooksAndCLI(unittest.TestCase):
    def test_demo_end_to_end_and_redaction(self):
        rep = run_demo_audit(redacted=False)
        self.assertEqual(rep.reliability.sessions_scanned, 30)
        self.assertEqual(rep.reliability.claude_sessions, 24)
        self.assertEqual(rep.reliability.codex_sessions, 6)
        self.assertLess(rep.score, 90)
        self.assertGreaterEqual(len(rep.hook_suggestions), 3)

        txt = render_terminal_report(rep, color=False)
        self.assertIn("acme-payments-api", txt)
        self.assertIn("src/webhooks/stripe_v1.py", txt)

        rep_red = run_demo_audit(redacted=True)
        txt_red = render_terminal_report(rep_red, color=False)
        json_red = report_to_json(rep_red)
        self.assertNotIn("acme-payments-api", txt_red)
        self.assertNotIn("stripe_v1.py", txt_red)
        self.assertNotIn("stripe_v1.py", json_red)
        self.assertIn("[redacted-project]", txt_red)

    def test_hooks_merge_is_idempotent(self):
        rep = run_demo_audit()
        snippet = build_claude_settings_snippet(rep.hook_suggestions)
        self.assertIn("hooks", snippet)
        with tempfile.TemporaryDirectory() as tmp:
            sp = os.path.join(tmp, ".claude", "settings.json")
            os.makedirs(os.path.dirname(sp), exist_ok=True)
            with open(sp, "w", encoding="utf-8") as f:
                json.dump({"theme": "dark", "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "echo hi"}]}]}}, f)

            r1 = merge_hooks_into_settings(sp, rep.hook_suggestions)
            self.assertGreater(r1["added"], 0)
            r2 = merge_hooks_into_settings(sp, rep.hook_suggestions)
            self.assertEqual(r2["added"], 0)
            with open(sp, "r", encoding="utf-8") as f:
                saved = json.loads(f.read())
            self.assertEqual(saved["theme"], "dark")

    def test_generated_hook_executes_and_blocks_real_input(self):
        import shlex
        import subprocess
        import sys
        rep = run_demo_audit()
        npm_hook = next(h for h in rep.hook_suggestions if h.rule_id == "prefer_pnpm_over_npm")
        if os.name == "nt":
            parts = shlex.split(npm_hook.command, posix=True)
            cmd_arg = [sys.executable, "-c", parts[2]]
            use_shell = False
        else:
            cmd_arg = npm_hook.command
            use_shell = True
        # Blocked case: npm install -> exit 2 + stderr explanation
        p_block = subprocess.run(
            cmd_arg,
            shell=use_shell,
            input=json.dumps({"tool_input": {"command": "npm install express"}}),
            text=True,
            capture_output=True,
        )
        self.assertEqual(p_block.returncode, 2)
        self.assertIn("pnpm", p_block.stderr)
        # Allowed case: pnpm install -> exit 0
        p_ok = subprocess.run(
            cmd_arg,
            shell=use_shell,
            input=json.dumps({"tool_input": {"command": "pnpm install express"}}),
            text=True,
            capture_output=True,
        )
        self.assertEqual(p_ok.returncode, 0)

    def test_cli_demo_hooks_json_and_fail_under(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["hooks", "--demo", "--no-color"])
        self.assertEqual(rc, 0)
        self.assertIn("PreToolUse", buf.getvalue())

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = cli.main(["--demo", "--json"])
        self.assertEqual(rc2, 0)
        parsed = json.loads(buf2.getvalue())
        self.assertIn("score", parsed)

        buf3 = io.StringIO()
        with redirect_stdout(buf3):
            rc3 = cli.main(["--demo", "--no-color", "--fail-under", "99"])
        self.assertEqual(rc3, 1)


if __name__ == "__main__":
    unittest.main()
