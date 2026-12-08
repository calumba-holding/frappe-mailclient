"""Generate frontend/src/client/contract.json and generated.ts from authoritative Python contract."""

from __future__ import annotations

from pathlib import Path

from mailclient.mail.http.shapes import write_contract_artifacts


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    write_contract_artifacts(root)
    print("Generated frontend/src/client/contract.json and frontend/src/client/generated.ts.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
