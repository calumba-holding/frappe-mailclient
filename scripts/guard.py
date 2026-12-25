"""Unbypassable architecture, ADR, and anti-suppression guard for frappe-mailclient."""

from __future__ import annotations

import ast
import io
import json
import os
import re
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from .verify_specs import binding_errors
else:
    from verify_specs import binding_errors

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

JS_SKIP_CALL = re.compile(
    r"\b(?:(?:test|it|describe)(?:\s*\.\s*describe)?\s*\.\s*(?:skip|fixme|only|todo|skipIf|runIf)|xit|xdescribe|xtest|fit|fdescribe)\s*(?:\.\s*each\s*)?\("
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


def check_transport(tree: ast.Module, rel: str) -> list[Violation]:
    violations: list[Violation] = []
    frappe_names = {"frappe"}
    document_apis = {"get_doc", "get_cached_doc", "new_doc", "delete_doc", "set_value"}
    forbidden_imports = {f"frappe.{name}" for name in document_apis} | {"frappe.db"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            frappe_names.update(alias.asname or "frappe" for alias in node.names if alias.name == "frappe")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            prefix = (node.module or "") + "." if isinstance(node, ast.ImportFrom) else ""
            for alias in node.names:
                name = prefix + alias.name
                if "_core" in name.split(".") or name in forbidden_imports or name.startswith("frappe.db."):
                    violations.append(
                        Violation(
                            "ADR-0001",
                            rel,
                            node.lineno,
                            f"Transport imports '{name}'.",
                            "Import domain actions and errors from mailclient.mail.",
                        )
                    )
        elif isinstance(node, ast.Attribute):
            direct = isinstance(node.value, ast.Name) and node.value.id in frappe_names
            database = (
                isinstance(node.value, ast.Attribute)
                and isinstance(node.value.value, ast.Name)
                and node.value.value.id in frappe_names
                and node.value.attr == "db"
            )
            if (
                node.attr == "_core"
                or (direct and node.attr in document_apis)
                or (database and node.attr != "exists")
            ):
                violations.append(
                    Violation(
                        "ADR-0001",
                        rel,
                        node.lineno,
                        f"Direct transport access to '{ast.unparse(node)}'.",
                        "Route document access and database writes through mailclient.mail.",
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
        or rel in {"mailclient/mail/jobs.py", "mailclient/mail/framework.py"}
    )
    if is_transport:
        violations.extend(check_transport(tree, rel))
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
        if isinstance(node, ast.ImportFrom):
            imported_names = {alias.name for alias in node.names}
            if is_compose and ("comments" in (node.module or "") or "comments" in imported_names):
                violations.append(
                    Violation(
                        adr="ADR-0005",
                        path=rel,
                        line=node.lineno,
                        message=f"Outbound compose module imports comments from '{node.module}'.",
                        fix="Remove the comments import so internal notes can never leak into outbound MIME.",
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
                if is_compose and alias.name == "mailclient.mail._core.comments":
                    violations.append(
                        Violation(
                            "ADR-0005",
                            rel,
                            node.lineno,
                            "Outbound compose module imports comments.",
                            "Remove the comments import so internal notes cannot enter outbound MIME.",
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
        elif (
            is_test
            and isinstance(node, ast.Call)
            and ast.unparse(node.func)
            in {
                "pytest.skip",
                "pytest.xfail",
                "pytest.importorskip",
                "self.skipTest",
            }
        ):
            violations.append(
                Violation(
                    "ADR-0004",
                    rel,
                    node.lineno,
                    f"Test bypass via {ast.unparse(node.func)}.",
                    "Run the test unconditionally and fix the failing behavior.",
                )
            )
        elif is_test and isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            for dec in node.decorator_list:
                dec_src = ast.unparse(dec.func if isinstance(dec, ast.Call) else dec)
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
    is_test = rel.endswith((".test.ts", ".spec.ts", ".test.js", ".spec.js")) or rel.startswith("e2e/")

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

        if is_test and (match := JS_SKIP_CALL.search(line)):
            violations.append(
                Violation(
                    "ADR-0004",
                    rel,
                    idx,
                    f"Skipped or focused test '{match.group()}' is forbidden.",
                    "Remove test filters so every test runs cleanly in CI.",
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

        if (
            rel.startswith("frontend/src/policy/")
            and not is_test
            and (".test(" in line or "new RegExp(" in line)
        ):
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
    paths = data.get("paths", []) if isinstance(data, dict) else []
    expected_ids = {f"GP-0{i}" for i in range(1, 8)}
    raw_ids = (
        [str(entry.get("id", "")) for entry in paths if isinstance(entry, dict)]
        if isinstance(paths, list)
        else []
    )
    actual_ids = set(raw_ids)
    missing_ids = sorted(expected_ids - actual_ids)
    extra_ids = sorted(actual_ids - expected_ids)
    has_duplicates = len(raw_ids) != len(actual_ids)
    if (
        not isinstance(paths, list)
        or len(raw_ids) != len(paths)
        or missing_ids
        or extra_ids
        or has_duplicates
    ):
        violations.append(
            Violation(
                adr="ADR-0003",
                path="specs/golden-paths.json",
                line=1,
                message=(
                    f"Golden path registry must contain exact unique GP-01..GP-07 "
                    f"(missing={missing_ids}, extra={extra_ids}, duplicates={has_duplicates})."
                ),
                fix="Register exactly GP-01 through GP-07 once each with owner files and E2E tests.",
            )
        )
        return violations

    for error in binding_errors(data):
        violations.append(
            Violation(
                "ADR-0003", "specs/golden-paths.json", 1, error,
                "Restore the required model and both configurations for each modeled path.",
            )
        )

    def real_file(value: object) -> bool:
        if not isinstance(value, str) or not value or Path(value).is_absolute():
            return False
        path = ROOT / value
        return path.resolve().is_relative_to(ROOT) and path.is_file()

    for entry in paths:
        gp_id = entry.get("id", "<unknown>")
        target = entry.get("e2e_test")
        if not real_file(target):
            violations.append(
                Violation(
                    adr="ADR-0003",
                    path="specs/golden-paths.json",
                    line=1,
                    message=f"{gp_id} references missing e2e_test: '{target}'.",
                    fix=f"Create '{target}' or update specs/golden-paths.json with the real owner artifact.",
                )
            )
        entry_point = entry.get("entry_point")
        if not isinstance(entry_point, str) or not entry_point.strip():
            violations.append(
                Violation(
                    "ADR-0003",
                    "specs/golden-paths.json",
                    1,
                    f"{gp_id} invalid entry_point.",
                    "Name the action where this flow starts.",
                )
            )
        for field in ("state_changes", "owner_files"):
            values = entry.get(field)
            if (
                not isinstance(values, list)
                or not values
                or not all(isinstance(value, str) and value.strip() for value in values)
                or len(set(values)) != len(values)
                or (field == "owner_files" and not all(real_file(value) for value in values))
            ):
                violations.append(
                    Violation(
                        "ADR-0003",
                        "specs/golden-paths.json",
                        1,
                        f"{gp_id} invalid {field}: {values!r}.",
                        "List unique state changes and existing in-repository owner files.",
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
