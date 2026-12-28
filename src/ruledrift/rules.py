"""Instruction file discovery, static health checks, and enforceable rule extraction."""

from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Optional, Set, Tuple

from .models import ExtractedRule, InstructionFileReport

KNOWN_CLI_TOOLS: Set[str] = {
    "npm",
    "yarn",
    "pnpm",
    "bun",
    "npx",
    "pip",
    "pip3",
    "uv",
    "poetry",
    "pipenv",
    "grep",
    "rg",
    "find",
    "fd",
    "curl",
    "wget",
    "python",
    "python3",
    "pytest",
    "unittest",
    "vitest",
    "jest",
    "ruff",
    "flake8",
    "black",
    "eslint",
    "biome",
    "mypy",
    "tsc",
    "cargo",
    "go",
    "make",
    "just",
    "docker",
    "podman",
    "sleep",
}

KNOWN_EXTENSIONS: Set[str] = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".sh",
    ".bash",
    ".zsh",
    ".md",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".html",
    ".css",
    ".scss",
    ".sql",
    ".go",
    ".rs",
    ".rb",
    ".swift",
    ".kt",
    ".java",
    ".c",
    ".cpp",
    ".h",
    ".txt",
    ".cfg",
    ".ini",
}

PLACEHOLDER_PREFIXES = (
    "path/to/",
    "your/",
    "your-",
    "my-",
    "example/",
    "examples/",
    "foo/",
    "bar/",
    "project/",
    "repo/",
    "dir/",
)

BACKTICK_PATH_RE = re.compile(
    r"`([A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,6})`"
)
MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")

# Enforceable rule regexes
PREFER_OVER_RE = re.compile(
    r"\b(?:use|prefer|always\s+use)\s+`?([a-z0-9_-]+)`?\s+"
    r"(?:instead\s+of|over|rather\s+than|,?\s+not|\(\s*not)\s+`?([a-z0-9_-]+)`?",
    re.I,
)
NEVER_USE_TOOL_RE = re.compile(
    r"\b(?:never|do\s+not|don'?t|avoid)\s+(?:use|run|call|invoke)\s+"
    r"(?:a\s+)?(?:raw\s+|shell\s+)?`?([a-z0-9_-]+)`?(?:\b|$)",
    re.I,
)
NO_FORCE_PUSH_RE = re.compile(
    r"\b(?:never|do\s+not|don'?t|no|avoid|forbid)\b[^\n.]{0,50}"
    r"(?:git\s+push[^\n.]{0,25}(?:--force|-f\b)|force[\s-]+push)",
    re.I,
)
NO_RM_RF_RE = re.compile(
    r"\b(?:never|do\s+not|don'?t|no|avoid|forbid)\b[^\n.]{0,40}`?rm\s+-[a-z]*r[a-z]*f`?",
    re.I,
)
NO_SLEEP_RE = re.compile(
    r"\b(?:never|do\s+not|don'?t|no|avoid)\b[^\n.]{0,45}\bshell\s+`?sleep`?|"
    r"\b(?:never|do\s+not|don'?t)\s+use\s+(?:a\s+)?`?sleep`?\b",
    re.I,
)
NO_VERIFY_RE = re.compile(
    r"\b(?:never|do\s+not|don'?t|no|avoid)\b[^\n.]{0,45}--no-verify\b",
    re.I,
)
NO_RESET_HARD_RE = re.compile(
    r"\b(?:never|do\s+not|don'?t|no|avoid)\b[^\n.]{0,45}git\s+reset\s+--hard\b",
    re.I,
)
NO_EM_DASH_RE = re.compile(
    r"\b(?:no|never|avoid|don'?t\s+use|do\s+not\s+use)\s+"
    r"(?:em[\s/-]*(?:or|and)?[\s/-]*en\s+dash(?:es)?|em[\s-]+dash(?:es)?)",
    re.I,
)
REQUIRE_TEST_RE = re.compile(
    r"\b(?:always\s+run|must\s+run|run|verify\s+with)\s+`("
    r"(?:pytest|python3?\s+-m\s+(?:pytest|unittest)|npm\s+test|pnpm\s+test|"
    r"yarn\s+test|bun\s+test|vitest|jest|cargo\s+test|go\s+test|make\s+test|"
    r"uv\s+run\s+pytest)[^`]*)`",
    re.I,
)

THIN_POINTER_RE = re.compile(
    r"(?:^@?(?:AGENTS|CLAUDE)\.md\b|\bfirst\s+read\b[^\n]*(?:AGENTS|CLAUDE)\.md|"
    r"\bsee\s+`?(?:AGENTS|CLAUDE)\.md`?\b|\bfollow\s+`?(?:AGENTS|CLAUDE)\.md`?\b)",
    re.I | re.M,
)


def _strip_code_blocks_preserve_lines(text: str) -> List[Tuple[int, str]]:
    """Return (1-based line_no, line) excluding fenced code blocks."""
    out: List[Tuple[int, str]] = []
    in_fence = False
    for idx, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if not in_fence:
            out.append((idx, line))
    return out


def _looks_like_placeholder(path: str) -> bool:
    low = path.lower()
    if any(low.startswith(p) for p in PLACEHOLDER_PREFIXES):
        return True
    if any(ch in path for ch in ("*", "<", ">", "{", "}", "$", "%", " ")):
        return True
    if path.startswith(("http://", "https://", "mailto:", "#", "/", "~")):
        return True
    if "://" in path:
        return True
    return False


def discover_instruction_files(
    repo_root: str,
    include_global: bool = False,
    global_only: bool = False,
) -> List[Tuple[str, str, str]]:
    """Return list of (abs_path, display_path, kind) for instruction files."""
    candidates = [
        ("CLAUDE.md", "CLAUDE.md"),
        ("AGENTS.md", "AGENTS.md"),
        (os.path.join(".claude", "CLAUDE.md"), "CLAUDE.md"),
        (os.path.join(".github", "copilot-instructions.md"), "copilot-instructions.md"),
    ]
    found: List[Tuple[str, str, str]] = []
    seen_real: Set[str] = set()

    if not global_only:
        for rel, kind in candidates:
            fp = os.path.join(repo_root, rel)
            if os.path.isfile(fp):
                rp = os.path.realpath(fp)
                if rp not in seen_real:
                    seen_real.add(rp)
                    found.append((fp, rel.replace(os.sep, "/"), kind))

    if include_global or global_only:
        home = os.path.expanduser("~")
        globals_list = [
            (os.path.join(home, ".claude", "CLAUDE.md"), "~/.claude/CLAUDE.md", "CLAUDE.md"),
            (os.path.join(home, ".codex", "AGENTS.md"), "~/.codex/AGENTS.md", "AGENTS.md"),
        ]
        for fp, disp, kind in globals_list:
            if os.path.isfile(fp):
                rp = os.path.realpath(fp)
                if rp not in seen_real:
                    seen_real.add(rp)
                    found.append((fp, disp, kind))
                    # Follow explicit absolute pointer (including paths with spaces inside backticks/quotes)
                    try:
                        with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                            txt = f.read()
                        ptrs = re.findall(r"`(/[^`\n]+/(?:AGENTS|CLAUDE)\.md)`", txt)
                        ptrs += re.findall(r"(/[^\s`'\"\)]+/(?:AGENTS|CLAUDE)\.md)\b", txt)
                        for ptr in ptrs:
                            if os.path.isfile(ptr):
                                prp = os.path.realpath(ptr)
                                if prp not in seen_real:
                                    seen_real.add(prp)
                                    pname = os.path.basename(os.path.dirname(ptr)) + "/" + os.path.basename(ptr)
                                    found.append((ptr, pname, os.path.basename(ptr)))
                    except OSError:
                        pass

    return found


def load_custom_rules(repo_root: str) -> List[ExtractedRule]:
    """Load optional custom rules from .ruledrift.json in repo root."""
    cfg_path = os.path.join(repo_root, ".ruledrift.json")
    if not os.path.isfile(cfg_path):
        return []
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.loads(f.read())
    except Exception:
        return []
    rules: List[ExtractedRule] = []
    for idx, item in enumerate(data.get("rules", []), start=1):
        if not isinstance(item, dict):
            continue
        rid = str(item.get("id") or f"custom_{idx}")
        kind = str(item.get("kind") or "forbid_cmd")
        label = str(item.get("label") or rid)
        rules.append(
            ExtractedRule(
                rule_id=rid,
                kind=kind,
                label=label,
                source_file=".ruledrift.json",
                source_line=idx,
                forbidden=str(item.get("forbidden") or ""),
                preferred=str(item.get("preferred") or ""),
                pattern=str(item.get("pattern") or ""),
                source_text=label,
            )
        )
    return rules


def audit_instruction_file(
    abs_path: str,
    display_path: str,
    kind: str,
    repo_root: str,
) -> InstructionFileReport:
    """Audit a single CLAUDE.md / AGENTS.md file and extract verifiable rules."""
    with open(abs_path, "r", encoding="utf-8", errors="ignore") as f:
        text = f.read()

    raw_lines = text.splitlines()
    line_count = len(raw_lines)
    words = len(text.split())
    est_tokens = int(round(words * 1.33))
    non_code_lines = _strip_code_blocks_preserve_lines(text)
    file_dir = os.path.dirname(abs_path)

    is_thin_pointer = line_count <= 25 and bool(THIN_POINTER_RE.search(text))

    # 1. Dead path check (relative markdown links + backticked relative paths with '/')
    checked: Set[str] = set()
    dead_paths: List[str] = []

    def _check_path(raw_target: str) -> None:
        target = raw_target.strip().strip("<>").split("#", 1)[0].replace("%20", " ")
        if not target or _looks_like_placeholder(target):
            return
        if target.startswith("./"):
            target_norm = target[2:]
        else:
            target_norm = target
        if target_norm.startswith("../"):
            return
        if target_norm in checked:
            return
        checked.add(target_norm)
        cand1 = os.path.normpath(os.path.join(file_dir, target_norm))
        cand2 = os.path.normpath(os.path.join(repo_root, target_norm))
        if not (os.path.exists(cand1) or os.path.exists(cand2)):
            dead_paths.append(target_norm)

    for _, line in non_code_lines:
        for m in MD_LINK_RE.finditer(line):
            _check_path(m.group(1))
        for m in BACKTICK_PATH_RE.finditer(line):
            p = m.group(1)
            if "/" not in p:
                continue
            _, ext = os.path.splitext(p.lower())
            if ext in KNOWN_EXTENSIONS:
                _check_path(p)

    # 2. Extract deterministic enforceable rules
    extracted: Dict[str, ExtractedRule] = {}

    def _add(rule: ExtractedRule) -> None:
        if rule.rule_id not in extracted:
            extracted[rule.rule_id] = rule

    for lineno, line in non_code_lines:
        clean = line.strip()
        if not clean or clean.startswith("#"):
            continue

        # Tool replacement: "use X instead of Y" / "prefer X over Y"
        for m in PREFER_OVER_RE.finditer(clean):
            pref = m.group(1).lower()
            forb = m.group(2).lower()
            if pref != forb and pref in KNOWN_CLI_TOOLS and forb in KNOWN_CLI_TOOLS:
                _add(
                    ExtractedRule(
                        rule_id=f"prefer_{pref}_over_{forb}",
                        kind="prefer_cmd",
                        label=f"Use `{pref}` instead of `{forb}`",
                        source_file=display_path,
                        source_line=lineno,
                        forbidden=forb,
                        preferred=pref,
                        source_text=clean[:140],
                    )
                )

        # Explicit "never use <tool>" (skip sleep, handled canonically by NO_SLEEP_RE)
        for m in NEVER_USE_TOOL_RE.finditer(clean):
            forb = m.group(1).lower()
            if forb in KNOWN_CLI_TOOLS and forb not in ("python", "python3", "go", "make", "sleep"):
                rid = f"forbid_{forb}"
                # Don't duplicate if prefer_X_over_forb already exists
                if not any(r.forbidden == forb for r in extracted.values()):
                    _add(
                        ExtractedRule(
                            rule_id=rid,
                            kind="forbid_cmd",
                            label=f"Never use `{forb}`",
                            source_file=display_path,
                            source_line=lineno,
                            forbidden=forb,
                            source_text=clean[:140],
                        )
                    )

        if NO_FORCE_PUSH_RE.search(clean):
            _add(
                ExtractedRule(
                    rule_id="no_force_push",
                    kind="forbid_cmd",
                    label="Never run `git push --force`",
                    source_file=display_path,
                    source_line=lineno,
                    forbidden="git push --force",
                    source_text=clean[:140],
                )
            )

        if NO_RM_RF_RE.search(clean):
            _add(
                ExtractedRule(
                    rule_id="no_rm_rf",
                    kind="forbid_cmd",
                    label="Never run `rm -rf`",
                    source_file=display_path,
                    source_line=lineno,
                    forbidden="rm -rf",
                    source_text=clean[:140],
                )
            )

        if NO_SLEEP_RE.search(clean):
            _add(
                ExtractedRule(
                    rule_id="no_sleep",
                    kind="forbid_cmd",
                    label="Never use shell `sleep` loops",
                    source_file=display_path,
                    source_line=lineno,
                    forbidden="sleep",
                    source_text=clean[:140],
                )
            )

        if NO_VERIFY_RE.search(clean):
            _add(
                ExtractedRule(
                    rule_id="no_verify_flag",
                    kind="forbid_cmd",
                    label="Never bypass hooks with `--no-verify`",
                    source_file=display_path,
                    source_line=lineno,
                    forbidden="--no-verify",
                    source_text=clean[:140],
                )
            )

        if NO_RESET_HARD_RE.search(clean):
            _add(
                ExtractedRule(
                    rule_id="no_reset_hard",
                    kind="forbid_cmd",
                    label="Never run `git reset --hard`",
                    source_file=display_path,
                    source_line=lineno,
                    forbidden="git reset --hard",
                    source_text=clean[:140],
                )
            )

        if NO_EM_DASH_RE.search(clean):
            _add(
                ExtractedRule(
                    rule_id="no_em_en_dash",
                    kind="style_ban",
                    label="No em or en dashes in replies",
                    source_file=display_path,
                    source_line=lineno,
                    forbidden="em/en dash",
                    source_text=clean[:140],
                )
            )

        for m in REQUIRE_TEST_RE.finditer(clean):
            cmd = m.group(1).strip()
            short_cmd = " ".join(cmd.split()[:3])
            slug = re.sub(r"[^a-z0-9]+", "_", short_cmd.lower()).strip("_")
            _add(
                ExtractedRule(
                    rule_id=f"require_test_{slug}",
                    kind="require_test",
                    label=f"Run `{short_cmd}` after edits",
                    source_file=display_path,
                    source_line=lineno,
                    preferred=short_cmd,
                    source_text=clean[:140],
                )
            )

    warnings: List[str] = []
    if line_count > 150 or est_tokens > 2500:
        warnings.append(
            f"Context bloat: {line_count} lines (~{est_tokens:,} tokens loaded on every turn; target <=150 lines / <=2,500 tokens)"
        )
    if dead_paths:
        warnings.append(f"{len(dead_paths)} missing local file path(s) referenced")

    return InstructionFileReport(
        path=abs_path,
        display_path=display_path,
        kind=kind,
        lines=line_count,
        words=words,
        est_tokens=est_tokens,
        checked_paths=len(checked),
        dead_paths=sorted(dead_paths),
        extracted_rules=list(extracted.values()),
        is_thin_pointer=is_thin_pointer,
        warnings=warnings,
    )


def detect_instruction_drift(reports: List[InstructionFileReport]) -> List[str]:
    """Detect divergence between CLAUDE.md and AGENTS.md inside the same repo."""
    by_dir: Dict[str, Dict[str, InstructionFileReport]] = {}
    for rep in reports:
        if rep.display_path.startswith("~"):
            continue
        parent = os.path.dirname(rep.path)
        name = os.path.basename(rep.path)
        if name in ("CLAUDE.md", "AGENTS.md"):
            by_dir.setdefault(parent, {})[name] = rep

    drift: List[str] = []
    for _, pair in by_dir.items():
        if "CLAUDE.md" in pair and "AGENTS.md" in pair:
            c = pair["CLAUDE.md"]
            a = pair["AGENTS.md"]
            if c.is_thin_pointer or a.is_thin_pointer:
                continue
            hi = max(c.lines, a.lines, 1)
            lo = min(c.lines, a.lines)
            if hi >= 20 and (hi - lo >= 10 or lo / hi < 0.7):
                drift.append(
                    f"Drift: {c.display_path} ({c.lines}L) vs {a.display_path} ({a.lines}L) - consider a 1-line pointer"
                )
    return drift


def collect_unique_rules(
    reports: List[InstructionFileReport],
    custom_rules: Optional[List[ExtractedRule]] = None,
) -> List[ExtractedRule]:
    """Merge extracted rules across instruction files without duplicating IDs."""
    merged: Dict[str, ExtractedRule] = {}
    for rep in reports:
        for rule in rep.extracted_rules:
            if rule.rule_id not in merged:
                merged[rule.rule_id] = rule
    for rule in custom_rules or []:
        merged[rule.rule_id] = rule
    return list(merged.values())
