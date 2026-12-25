"""Targeted security and invariant mutation testing on _core/triage_policy.py and sanitize.py."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORT_PATH = ROOT / "proof/security/mutation-report.json"
PACKAGE = "mailclient"
TEST_FILE = "tests/test_fuzz_and_security.py"

MUTANTS = [
    (
        "M1_allow_agent_send",
        "test_agent_policy_never_allows_auto_send_and_collision_blocks_stale_send",
        "mailclient/mail/_core/triage_policy.py",
        'if op_kind == "send" and (is_agent_user or via != "human_ui"):\n        return "deny"',
        'if op_kind == "send" and (is_agent_user or via != "human_ui"):\n        return "apply"',
    ),
    (
        "M2_skip_seal_hash_check",
        "test_post_seal_mutation_always_invalidates_send_seal",
        "mailclient/mail/_core/triage_policy.py",
        "if sealed_sha256 != payload_sha256:",
        "if False and sealed_sha256 != payload_sha256:",
    ),
    (
        "M3_skip_inbound_collision_check",
        "test_agent_policy_never_allows_auto_send_and_collision_blocks_stale_send",
        "mailclient/mail/_core/triage_policy.py",
        "if current_inbound_rev != base_inbound_rev:",
        "if False and current_inbound_rev != base_inbound_rev:",
    ),
    (
        "M4_skip_revision_aware_undo_inbound_check",
        "test_block_patch_conflict_and_revision_aware_undo_under_inbound_arrival",
        "mailclient/mail/_core/triage_policy.py",
        "if state.inbound_rev != undo.expected_inbound_rev:",
        "if False and state.inbound_rev != undo.expected_inbound_rev:",
    ),
    (
        "M5_skip_hidden_prompt_strip",
        "test_prompt_and_xss_injection_quarantined",
        "mailclient/mail/_core/sanitize.py",
        "cleaned = _strip_hidden_elements(strip_invisible_chars(raw_html))",
        "cleaned = strip_invisible_chars(raw_html)",
    ),
    (
        "M6_skip_header_injection_check",
        "test_header_injection_always_rejected",
        "mailclient/mail/_core/sanitize.py",
        'for forbidden in ("\\r", "\\n", "\\x00"):',
        "for forbidden in ():",
    ),
]


def _python_only(directory: str, names: list[str]) -> set[str]:
    return {
        name
        for name in names
        if (path := Path(directory) / name).is_symlink()
        or (path.is_dir() and name in {"__pycache__", "public", "node_modules"})
        or (path.is_file() and path.suffix != ".py")
    }


def _snapshot(dest: Path) -> None:
    shutil.copytree(ROOT / PACKAGE, dest / PACKAGE, ignore=_python_only)
    (dest / TEST_FILE).parent.mkdir(parents=True)
    shutil.copy2(ROOT / TEST_FILE, dest / TEST_FILE)
    shutil.copy2(ROOT / "pyproject.toml", dest / "pyproject.toml")


def main() -> int:
    results: list[dict[str, object]] = []
    survived = 0

    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "snapshot"
        _snapshot(snapshot)
        for mutant_id, test, rel_path, target, replacement in MUTANTS:
            original = (snapshot / rel_path).read_text(encoding="utf-8")
            if target not in original:
                print(f"Mutant {mutant_id} target not found in {rel_path}.", file=sys.stderr)
                return 1
            workdir = Path(tmp) / mutant_id
            shutil.copytree(snapshot, workdir)
            (workdir / rel_path).write_text(original.replace(target, replacement, 1), encoding="utf-8")
            xml = workdir / "result.xml"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "pytest",
                    "-q",
                    "-x",
                    "-p",
                    "no:cacheprovider",
                    f"--junitxml={xml}",
                    f"{TEST_FILE}::{test}",
                ],
                cwd=workdir,
                capture_output=True,
                text=True,
                check=False,
            )
            killed = (
                proc.returncode == 1
                and xml.exists()
                and ET.parse(xml).find(".//testcase/failure") is not None
            )
            if proc.returncode and not killed:
                print(f"{mutant_id} failed to run:\n{proc.stdout}\n{proc.stderr}", file=sys.stderr)
                return 1
            if not killed:
                survived += 1
            results.append(
                {
                    "id": mutant_id,
                    "file": rel_path,
                    "killed": killed,
                    "exit_code": proc.returncode,
                }
            )

    report = {
        "total_mutants": len(MUTANTS),
        "killed": len(MUTANTS) - survived,
        "survived": survived,
        "kill_rate": round(((len(MUTANTS) - survived) / len(MUTANTS)) * 100, 1),
        "mutants": results,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if survived > 0:
        print(f"Mutation testing failed: {survived} mutant(s) survived.", file=sys.stderr)
        return 1
    print(f"Targeted mutation testing passed: {len(MUTANTS)}/{len(MUTANTS)} mutants killed (100%).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
