"""Reuse a successful pair of TLC suites for identical inputs during development and CI."""

import argparse
import fcntl
import hashlib
import json
import platform
import subprocess
import sys

from verify_specs import MODEL_KEYS, REGISTRY_PATH, ROOT, modeled_paths, sha256_file, verify_drift_lock

CACHE = ROOT / ".cache/tlc-passed"


def fingerprint() -> str:
    registry = json.loads(REGISTRY_PATH.read_text())
    bindings = [{k: gp[k] for k in ("id", "owner_files", *MODEL_KEYS)} for gp in modeled_paths(registry)]
    inputs = [
        ROOT / "scripts/check_specs.py",
        ROOT / "scripts/verify_specs.py",
        ROOT / "scripts/verify_negative_specs.py",
        ROOT / "scripts/ensure-tla.sh",
        *(p for p in (ROOT / "specs/tla").rglob("*") if p.is_file()),
    ]
    java = subprocess.check_output(["java", "-version"], stderr=subprocess.STDOUT, text=True)
    files = [(str(p.relative_to(ROOT)), sha256_file(p)) for p in sorted(set(inputs))]
    data = [platform.system(), platform.machine(), platform.python_version(), java, bindings, files]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def check(*, fresh: bool) -> int:
    registry = json.loads(REGISTRY_PATH.read_text())
    errors = verify_drift_lock(registry)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1

    key = fingerprint()
    if not fresh and CACHE.is_file() and CACHE.read_bytes() == key.encode():
        print("Verified owner drift. Reusing passing TLC models and controls (make specs forces a rerun).")
        return 0

    CACHE.unlink(missing_ok=True)
    for script in ("verify_specs.py", "verify_negative_specs.py"):
        result = subprocess.run([sys.executable, ROOT / "scripts" / script], cwd=ROOT)
        if result.returncode:
            return result.returncode

    if fingerprint() != key or verify_drift_lock(json.loads(REGISTRY_PATH.read_text())):
        print("Model inputs or owner files changed during verification. Run again.", file=sys.stderr)
        return 1
    CACHE.write_text(key)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fresh", action="store_true", help="Run both suites even on a cache hit.")
    parser.add_argument("--key", action="store_true", help="Print the CI cache key.")
    args = parser.parse_args()
    if args.key:
        print(fingerprint())
        return 0

    # Concurrent agents in the same checkout can share the first successful run.
    CACHE.parent.mkdir(exist_ok=True)
    with (CACHE.parent / "tlc.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return check(fresh=args.fresh)


if __name__ == "__main__":
    raise SystemExit(main())
