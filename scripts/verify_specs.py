from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = ROOT / "specs/golden-paths.json"
DRIFT_LOCK_PATH = ROOT / "specs/drift-lock.json"
TLA_PROOF_PATH = ROOT / "proof/tla/tla-results.json"

MODELED_PATHS = ("GP-02", "GP-03", "GP-04")
MODEL_KEYS = ("tla_spec", "tla_cfg", "tla_broken_cfg")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ensure_tla_jar() -> Path:
    proc = subprocess.run(
        [str(ROOT / "scripts/ensure-tla.sh")],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    )
    return Path(proc.stdout.strip().splitlines()[-1])


def run_tlc(jar: Path, spec_path: Path, cfg_path: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="tlc-meta-") as meta_dir:
        cmd = [
            "java",
            "-Xmx512m",
            "-XX:+UseParallelGC",
            "-cp",
            str(jar),
            "tlc2.TLC",
            "-deadlock",
            "-cleanup",
            "-noGenerateSpecTE",
            "-metadir",
            meta_dir,
            "-config",
            str(cfg_path),
            str(spec_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(spec_path.parent))
        output = (proc.stdout + "\n" + proc.stderr).strip()
        return {
            "exit_code": proc.returncode,
            "spec": spec_path.relative_to(ROOT).as_posix(),
            "cfg": cfg_path.relative_to(ROOT).as_posix(),
            "invariant_violated": "is violated." in output,
            "summary_lines": [
                line
                for line in output.splitlines()
                if (
                    "states generated" in line
                    or "Model checking completed" in line
                    or "is violated." in line
                    or "Finished in" in line
                )
            ],
        }


def binding_errors(registry: dict[str, Any]) -> list[str]:
    errors = []
    seen = set()
    for gp in registry["paths"]:
        gp_id = gp["id"]
        if gp_id in seen:
            errors.append(f"[{gp_id}] Duplicate golden path.")
        seen.add(gp_id)
        if gp_id not in MODELED_PATHS:
            for key in MODEL_KEYS:
                if key in gp:
                    errors.append(f"[{gp_id}] Unexpected {key} on an unmodeled path.")
            continue
        for key in MODEL_KEYS:
            value = gp.get(key)
            if not isinstance(value, str) or not value or Path(value).is_absolute():
                errors.append(f"[{gp_id}] Missing or invalid {key}: {value!r}.")
                continue
            path = (ROOT / value).resolve()
            if not path.is_relative_to(ROOT / "specs/tla") or not path.is_file():
                errors.append(f"[{gp_id}] Invalid {key}: {value!r}.")
    errors.extend(f"[{gp_id}] Missing modeled path." for gp_id in MODELED_PATHS if gp_id not in seen)
    return errors


def modeled_paths(registry: dict[str, Any]) -> list[dict[str, Any]]:
    return [gp for gp in registry["paths"] if gp["id"] in MODELED_PATHS]


def compute_drift_lock(registry: dict[str, Any]) -> dict[str, Any]:
    entries: dict[str, Any] = {}
    for gp in modeled_paths(registry):
        gp_id = str(gp["id"])
        owner_hashes = {
            rel: sha256_file(ROOT / rel)
            for rel in gp["owner_files"]
        }
        entries[gp_id] = {
            "tla_spec": gp["tla_spec"],
            "tla_spec_sha256": sha256_file(ROOT / gp["tla_spec"]),
            "tla_cfg_sha256": sha256_file(ROOT / gp["tla_cfg"]),
            "tla_broken_cfg_sha256": sha256_file(ROOT / gp["tla_broken_cfg"]),
            "owner_files_sha256": owner_hashes,
        }
    return {"version": "1.0.0", "locks": entries}


def verify_drift_lock(registry: dict[str, Any]) -> list[str]:
    if not DRIFT_LOCK_PATH.exists():
        return [
            "Missing specs/drift-lock.json. Fix: run 'uv run python scripts/verify_specs.py --update-lock'."
        ]
    errors = binding_errors(registry)
    if errors:
        return errors
    recorded = json.loads(DRIFT_LOCK_PATH.read_text(encoding="utf-8"))
    current = compute_drift_lock(registry)
    errors += [
        f"[{gp_id}] Stale entry in specs/drift-lock.json. Fix: run 'uv run python scripts/verify_specs.py --update-lock'."
        for gp_id in sorted(recorded.get("locks", {}).keys() - current["locks"].keys())
    ]
    for gp_id, cur_entry in current["locks"].items():
        rec_entry = recorded.get("locks", {}).get(gp_id)
        if rec_entry is None:
            errors.append(
                f"[{gp_id}] Missing from specs/drift-lock.json. Fix: update spec and run verify_specs.py --update-lock."
            )
            continue
        owners = cur_entry["owner_files_sha256"]
        previous = rec_entry.get("owner_files_sha256", {})
        for rel in sorted(owners.keys() | previous.keys()):
            if previous.get(rel) != owners.get(rel):
                errors.append(
                    f"[{gp_id}] Drift detected in modeled owner file '{rel}'. "
                    f"Fix: verify {cur_entry['tla_spec']} matches the change and run 'uv run python scripts/verify_specs.py --update-lock'."
                )
        for key in ("tla_spec_sha256", "tla_cfg_sha256", "tla_broken_cfg_sha256"):
            if rec_entry.get(key) != cur_entry[key]:
                errors.append(
                    f"[{gp_id}] Spec digest changed ({key}). Fix: run 'uv run python scripts/verify_specs.py --update-lock'."
                )
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify TLA+ specs, broken configs, and drift lock.")
    parser.add_argument("--update-lock", action="store_true", help="Regenerate specs/drift-lock.json after TLC passes.")
    args = parser.parse_args()

    registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    errors = binding_errors(registry)
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1
    jar = ensure_tla_jar()

    results: list[dict[str, Any]] = []
    failures: list[str] = []

    for gp in modeled_paths(registry):
        gp_id = str(gp["id"])
        spec_path = ROOT / gp["tla_spec"]
        cfg_path = ROOT / gp["tla_cfg"]
        broken_path = ROOT / gp["tla_broken_cfg"]

        ok_res = run_tlc(jar, spec_path, cfg_path)
        broken_res = run_tlc(jar, spec_path, broken_path)

        passed_good = ok_res["exit_code"] == 0 and not ok_res["invariant_violated"]
        caught_broken = broken_res["exit_code"] != 0 and broken_res["invariant_violated"]

        results.append(
            {
                "id": gp_id,
                "name": gp["name"],
                "good": ok_res,
                "broken": broken_res,
                "passed_good": passed_good,
                "caught_broken": caught_broken,
            }
        )
        if not passed_good:
            failures.append(f"[{gp_id}] Passing config {gp['tla_cfg']} failed TLC.")
        if not caught_broken:
            failures.append(
                f"[{gp_id}] Broken config {gp['tla_broken_cfg']} did NOT fail with an invariant violation."
            )

    TLA_PROOF_PATH.parent.mkdir(parents=True, exist_ok=True)
    TLA_PROOF_PATH.write_text(
        json.dumps({"results": results, "all_passed": not failures}, indent=2) + "\n",
        encoding="utf-8",
    )

    if failures:
        for msg in failures:
            print(msg, file=sys.stderr)
        return 1

    if args.update_lock:
        lock = compute_drift_lock(registry)
        DRIFT_LOCK_PATH.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
        print(f"Verified all {len(results)} TLA+ specs (+ broken configs) and updated specs/drift-lock.json.")
        return 0

    drift_errors = verify_drift_lock(registry)
    if drift_errors:
        for err in drift_errors:
            print(err, file=sys.stderr)
        return 1

    print(f"Verified all {len(results)} TLA+ specs (pass + broken-cfg negative proof) and drift lock.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
