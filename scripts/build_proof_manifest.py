"""Generate proof/manifest.json binding every committed proof artifact to commit SHA and SHA256."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROOF_DIR = ROOT / "proof"
MANIFEST_PATH = PROOF_DIR / "manifest.json"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def current_commit() -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() or "uncommitted"


def proof_files() -> list[Path]:
    names = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "proof/"],
        cwd=ROOT,
    )
    return sorted(ROOT / os.fsdecode(name) for name in names.split(b"\0") if name)


def main() -> int:
    artifacts: list[dict[str, object]] = []
    for path in proof_files():
        if not path.is_file() or path == MANIFEST_PATH:
            continue
        rel = path.relative_to(ROOT).as_posix()
        artifacts.append(
            {
                "path": rel,
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            }
        )

    manifest = {
        "generated_at": datetime.now(UTC).isoformat(),
        "base_commit": current_commit(),
        "regenerate_command": "make prove",
        "artifact_count": len(artifacts),
        "artifacts": artifacts,
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote proof/manifest.json with {len(artifacts)} verifiable artifacts.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
