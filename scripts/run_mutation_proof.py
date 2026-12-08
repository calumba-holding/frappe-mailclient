"""Targeted security and invariant mutation testing on _core/triage_policy.py and sanitize.py."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORT_PATH = ROOT / "proof/security/mutation-report.json"

MUTANTS = [
    (
        "M1_allow_agent_send",
        "mailclient/mail/_core/triage_policy.py",
        'if op_kind == "send" and (is_agent_user or via != "human_ui"):\n        return "deny"',
        'if op_kind == "send" and (is_agent_user or via != "human_ui"):\n        return "apply"',
    ),
    (
        "M2_skip_seal_hash_check",
        "mailclient/mail/_core/triage_policy.py",
        "if sealed_sha256 != payload_sha256:",
        "if False and sealed_sha256 != payload_sha256:",
    ),
    (
        "M3_skip_inbound_collision_check",
        "mailclient/mail/_core/triage_policy.py",
        "if current_inbound_rev != base_inbound_rev:",
        "if False and current_inbound_rev != base_inbound_rev:",
    ),
    (
        "M4_skip_revision_aware_undo_inbound_check",
        "mailclient/mail/_core/triage_policy.py",
        "if state.inbound_rev != undo.expected_inbound_rev:",
        "if False and state.inbound_rev != undo.expected_inbound_rev:",
    ),
    (
        "M5_skip_hidden_prompt_strip",
        "mailclient/mail/_core/sanitize.py",
        "cleaned = _strip_hidden_elements(strip_invisible_chars(raw_html))",
        "cleaned = strip_invisible_chars(raw_html)",
    ),
    (
        "M6_skip_header_injection_check",
        "mailclient/mail/_core/sanitize.py",
        'for forbidden in ("\\r", "\\n", "\\x00"):',
        'for forbidden in ():',
    ),
]


def main() -> int:
    results: list[dict[str, object]] = []
    survived = 0

    for mutant_id, rel_path, target, replacement in MUTANTS:
        path = ROOT / rel_path
        original = path.read_text(encoding="utf-8")
        if target not in original:
            print(f"Mutant {mutant_id} target not found in {rel_path}.", file=sys.stderr)
            return 1
        try:
            path.write_text(original.replace(target, replacement, 1), encoding="utf-8")
            proc = subprocess.run(
                ["uv", "run", "pytest", "-q", "tests/test_fuzz_and_security.py"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            killed = proc.returncode != 0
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
        finally:
            path.write_text(original, encoding="utf-8")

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
