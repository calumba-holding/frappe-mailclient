"""Unbypassable architecture, ADR, and anti-suppression guard for frappe-mailclient."""

from __future__ import annotations

import ast
import io
import json
import os
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_MODULE_STEMS = frozenset({"utils", "helpers", "common", "misc", "shared_utils"})

PY_SUPPRESSION_TOKENS = (
    "noqa",
    "type: ignore",
    "type:ignore",
    "pyright: ignore",
    "mypy: ignore",
    "ruff: noqa",
)

JS_SUPPRESSION_TOKENS = (
    "eslint-disable",
    "oxlint-disable",
    "@ts-ignore",
    "@ts-expect-error",
    "@ts-nocheck",
)

JS_SKIP_CALLS = (
    "test.skip(",
    "it.skip(",
    "describe.skip(",
    "test.fixme(",
    "xit(",
    "xdescribe(",
    "test.only(",
    "it.only(",
    "describe.only(",
)

PROTECTED_GUARD_PATHS = (
    "scripts/guard.py",
    "scripts/verify_specs.py",
    ".oxlintrc.json",
    "knip.json",
    "specs/golden-paths.json",
    "specs/drift-lock.json",
)

SKIP_DIRS = frozenset(
    {
        ".git",
        ".cache",
        ".venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "dist",
        "build",
        "states",
        "proof",
    }
)


@dataclass(frozen=True)
class Violation:
    adr: str
    path: str
    line: int
    message: str
    fix: str


def iter_source_files(suffixes: tuple[str, ...]) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        base = Path(dirpath)
        for fname in filenames:
            path = base / fname
            if path.suffix in suffixes:
                rel = path.relative_to(ROOT).as_posix()
                if rel.startswith("mailclient/public/frontend/"):
                    continue
                found.append(path)
    return sorted(found)


def check_forbidden_module_names() -> list[Violation]:
    violations: list[Violation] = []
    for path in iter_source_files((".py", ".ts", ".vue", ".js")):
        rel = path.relative_to(ROOT).as_posix()
        if path.stem in FORBIDDEN_MODULE_STEMS:
            violations.append(
                Violation(
                    adr="ADR-0002",
                    path=rel,
                    line=1,
                    message=f"Forbidden catch-all module name '{path.name}'.",
                    fix="Move functions into their domain owner module under mailclient/mail/_core/ or frontend/src/policy/.",
                )
            )
    return violations


def check_python_file(path: Path) -> list[Violation]:
    violations: list[Violation] = []
    rel = path.relative_to(ROOT).as_posix()
    source = path.read_text(encoding="utf-8")

    if rel != "scripts/guard.py":
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for tok in tokens:
            if tok.type == tokenize.COMMENT:
                lower = tok.string.lower()
                for marker in PY_SUPPRESSION_TOKENS:
                    if marker in lower:
                        violations.append(
                            Violation(
                                adr="ADR-0004",
                                path=rel,
                                line=tok.start[0],
                                message=f"Inline lint/type suppression '{marker}' is forbidden.",
                                fix="Fix the underlying type or lint error instead of silencing the checker.",
                            )
                        )

    tree = ast.parse(source, filename=rel)

    is_transport = (
        rel.startswith("mailclient/mail/http/")
        or rel.startswith("mailclient/mail/mcp/")
        or rel == "mailclient/mail/jobs.py"
    )
    is_compose = rel == "mailclient/mail/_core/compose.py"
    is_test = "/tests/" in rel or rel.startswith("tests/")

    if is_compose and ("tabComment" in source or '"Comment"' in source or "'Comment'" in source):
        violations.append(
            Violation(
                adr="ADR-0005",
                path=rel,
                line=1,
                message="Outbound compose module references Comment/tabComment.",
                fix="Keep internal team comments strictly isolated from outbound email assembly.",
            )
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported_names = {alias.name for alias in node.names}
            if is_compose and ("comments" in node.module or "comments" in imported_names):
                violations.append(
                    Violation(
                        adr="ADR-0005",
                        path=rel,
                        line=node.lineno,
                        message=f"Outbound compose module imports comments from '{node.module}'.",
                        fix="Remove the comments import so internal notes can never leak into outbound MIME.",
                    )
                )
            if is_transport and node.module.startswith("mailclient.mail._core"):
                violations.append(
                    Violation(
                        adr="ADR-0001",
                        path=rel,
                        line=node.lineno,
                        message=f"Transport module imports private core '{node.module}'.",
                        fix="Import only public facades and errors from 'mailclient.mail'.",
                    )
                )
            if node.module == "re" and rel.startswith("mailclient/"):
                violations.append(
                    Violation(
                        adr="ADR-0002",
                        path=rel,
                        line=node.lineno,
                        message="Production module imports 're'; avoid regex validation/parsing.",
                        fix="Use structured parsing, email.parser, html.parser, or typed validators.",
                    )
                )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if is_transport and alias.name.startswith("mailclient.mail._core"):
                    violations.append(
                        Violation(
                            adr="ADR-0001",
                            path=rel,
                            line=node.lineno,
                            message=f"Transport module imports private core '{alias.name}'.",
                            fix="Import only public facades and errors from 'mailclient.mail'.",
                        )
                    )
                if alias.name == "re" and rel.startswith("mailclient/"):
                    violations.append(
                        Violation(
                            adr="ADR-0002",
                            path=rel,
                            line=node.lineno,
                            message="Production module imports 're'; avoid regex validation/parsing.",
                            fix="Use structured parsing, email.parser, html.parser, or typed validators.",
                        )
                    )
        elif isinstance(node, ast.Attribute) and is_transport:
            if (
                isinstance(node.value, ast.Attribute)
                and isinstance(node.value.value, ast.Name)
                and node.value.value.id == "frappe"
                and node.value.attr == "db"
                and node.attr in {"set_value", "sql", "delete", "commit"}
            ):
                violations.append(
                    Violation(
                        adr="ADR-0001",
                        path=rel,
                        line=node.lineno,
                        message=f"Direct frappe.db.{node.attr} call in transport layer.",
                        fix="Route all reads and mutations through a facade in mailclient/mail/__init__.py.",
                    )
                )
        elif is_test and isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for dec in node.decorator_list:
                dec_src = ast.unparse(dec)
                if "skip" in dec_src or "xfail" in dec_src:
                    violations.append(
                        Violation(
                            adr="ADR-0004",
                            path=rel,
                            line=dec.lineno,
                            message=f"Skipped or xfailed test decorator '{dec_src}'.",
                            fix="Fix the test or delete it if it is low-signal; never leave skipped tests.",
                        )
                    )
    return violations


def scan_js_comments_and_skips(path: Path) -> list[Violation]:
    violations: list[Violation] = []
    rel = path.relative_to(ROOT).as_posix()
    if rel.endswith("generated.ts"):
        return violations

    lines = path.read_text(encoding="utf-8").splitlines()
    in_block_comment = False
    is_test = rel.endswith(".test.ts") or rel.startswith("e2e/")

    for idx, line in enumerate(lines, start=1):
        lower = line.lower()
        stripped = line.strip()
        is_comment = in_block_comment or stripped.startswith("//") or "/*" in line or "//" in line
        if "/*" in line and "*/" not in line:
            in_block_comment = True
        if "*/" in line:
            in_block_comment = False

        if is_comment:
            for marker in JS_SUPPRESSION_TOKENS:
                if marker in lower:
                    violations.append(
                        Violation(
                            adr="ADR-0004",
                            path=rel,
                            line=idx,
                            message=f"Inline suppression '{marker}' is forbidden.",
                            fix="Resolve the lint or TypeScript error directly instead of disabling the rule.",
                        )
                    )

        if is_test:
            for call in JS_SKIP_CALLS:
                if call in line:
                    violations.append(
                        Violation(
                            adr="ADR-0004",
                            path=rel,
                            line=idx,
                            message=f"Skipped or focused test '{call}' is forbidden.",
                            fix="Remove .skip/.only/.fixme so every test runs cleanly in CI.",
                        )
                    )

        if rel.startswith("frontend/src/webmcp/") and ("fetch(" in line or "XMLHttpRequest" in line):
            violations.append(
                Violation(
                    adr="ADR-0001",
                    path=rel,
                    line=idx,
                    message="WebMCP tool calls raw fetch/XHR directly instead of client actions.",
                    fix="Delegate WebMCP tools through the canonical frontend action store.",
                )
            )

        if rel.startswith("frontend/src/policy/") and not is_test and (".test(" in line or "new RegExp(" in line):
            violations.append(
                Violation(
                    adr="ADR-0002",
                    path=rel,
                    line=idx,
                    message="Policy module uses regex matching (.test / new RegExp).",
                    fix="Use explicit structural string checks (.includes) instead of regexes.",
                )
            )

    return violations


def check_golden_path_registry() -> list[Violation]:
    violations: list[Violation] = []
    registry_path = ROOT / "specs/golden-paths.json"
    if not registry_path.exists():
        violations.append(
            Violation(
                adr="ADR-0003",
                path="specs/golden-paths.json",
                line=1,
                message="Golden path registry specs/golden-paths.json is missing.",
                fix="Restore specs/golden-paths.json registering GP-01 through GP-07.",
            )
        )
        return violations

    data = json.loads(registry_path.read_text(encoding="utf-8"))
    paths = data.get("paths", [])
    expected_ids = {f"GP-0{i}" for i in range(1, 8)}
    raw_ids = [str(entry.get("id", "")) for entry in paths if isinstance(entry, dict)] if isinstance(paths, list) else []
    actual_ids = set(raw_ids)
    missing_ids = sorted(expected_ids - actual_ids)
    extra_ids = sorted(actual_ids - expected_ids)
    has_duplicates = len(raw_ids) != len(actual_ids)
    if not isinstance(paths, list) or missing_ids or extra_ids or has_duplicates:
        violations.append(
            Violation(
                adr="ADR-0003",
                path="specs/golden-paths.json",
                line=1,
                message=(
                    f"Golden path registry must contain exact unique GP-01..GP-07 "
                    f"(missing={missing_ids}, extra={extra_ids}, duplicates={has_duplicates})."
                ),
                fix="Register exactly GP-01 through GP-07 once each with owner files, TLA+ specs, broken configs, and E2E tests.",
            )
        )
        return violations

    for entry in paths:
        gp_id = entry.get("id", "<unknown>")
        for key in ("tla_spec", "tla_cfg", "tla_broken_cfg", "e2e_test"):
            target = entry.get(key)
            if not target or not (ROOT / target).exists():
                violations.append(
                    Violation(
                        adr="ADR-0003",
                        path="specs/golden-paths.json",
                        line=1,
                        message=f"{gp_id} references missing {key}: '{target}'.",
                        fix=f"Create '{target}' or update specs/golden-paths.json with the real owner artifact.",
                    )
                )
        for owner_file in entry.get("owner_files", []):
            if not (ROOT / owner_file).exists():
                violations.append(
                    Violation(
                        adr="ADR-0003",
                        path="specs/golden-paths.json",
                        line=1,
                        message=f"{gp_id} owner file missing: '{owner_file}'.",
                        fix=f"Ensure '{owner_file}' exists and is listed in specs/drift-lock.json.",
                    )
                )
    return violations


def run_all_guards() -> list[Violation]:
    violations: list[Violation] = []
    violations.extend(check_forbidden_module_names())
    for py_file in iter_source_files((".py",)):
        violations.extend(check_python_file(py_file))
    for js_file in iter_source_files((".ts", ".vue", ".js", ".mjs")):
        violations.extend(scan_js_comments_and_skips(js_file))
    violations.extend(check_golden_path_registry())
    return violations


def main() -> int:
    violations = run_all_guards()
    if violations:
        for v in violations:
            print(f"[{v.adr}] {v.path}:{v.line}: {v.message}\n  Fix: {v.fix}", file=sys.stderr)
        print(f"\nGuard failed with {len(violations)} violation(s).", file=sys.stderr)
        return 1
    print("All repository guards passed (ADR-0001..ADR-0005).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
