"""Map changed files to affected Golden Path E2E tests (full suite on core edits)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = ROOT / "specs/golden-paths.json"


def select_tests(changed_files: list[str]) -> dict[str, object]:
    registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    core_files = set(registry.get("core_shared_files", []))
    all_e2e = [str(gp["e2e_test"]) for gp in registry["paths"]]

    if any(f in core_files for f in changed_files):
        return {"mode": "full_core_change", "tests": all_e2e, "paths": [gp["id"] for gp in registry["paths"]]}

    selected_tests: list[str] = []
    selected_paths: list[str] = []
    for gp in registry["paths"]:
        watched = set(gp["owner_files"]) | {gp["tla_spec"], gp["tla_cfg"], gp["e2e_test"]}
        if any(f in watched for f in changed_files):
            selected_paths.append(str(gp["id"]))
            selected_tests.append(str(gp["e2e_test"]))

    return {"mode": "selective", "tests": selected_tests, "paths": selected_paths}


def main() -> int:
    if len(sys.argv) > 1:
        changed = sys.argv[1:]
    else:
        proc = subprocess.run(
            ["git", "diff", "--name-only", "HEAD~1", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        changed = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    selection = select_tests(changed)
    print(json.dumps(selection, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
