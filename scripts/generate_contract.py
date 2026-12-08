"""Generate or drift-check frontend/src/client/contract.json and generated.ts."""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from mailclient.mail.http.shapes import write_contract_artifacts


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate or verify Mailclient contract artifacts.")
    parser.add_argument("--check", action="store_true", help="Fail if committed contract files drift.")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent.parent
    if not args.check:
        write_contract_artifacts(root)
        print("Generated frontend/src/client/contract.json and frontend/src/client/generated.ts.")
        return 0

    with tempfile.TemporaryDirectory(prefix="contract-check-") as tmp:
        tmp_root = Path(tmp)
        write_contract_artifacts(tmp_root)
        for rel in ("frontend/src/client/contract.json", "frontend/src/client/generated.ts"):
            expected = (tmp_root / rel).read_text(encoding="utf-8")
            actual_path = root / rel
            if not actual_path.exists() or actual_path.read_text(encoding="utf-8") != expected:
                print(
                    f"Contract drift detected in {rel}. Fix: run 'uv run python scripts/generate_contract.py'.",
                    file=sys.stderr,
                )
                return 1
    print("Contract artifacts match authoritative Python schema.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
