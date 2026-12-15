"""Run the factored GP-03 models and the declared TLA+ negative and witness configs.

FACTORED names the passing configs of models outside the golden-path registry; each must exit 0.
CONTROLS names every config in specs/tla/negative and the TLC exit code and first `Error:` line it
must produce. The run fails if a declared config is missing, an undeclared one exists, a config fails
for another reason (parse error, timeout, another property), or the suite is empty.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from verify_specs import ROOT, ensure_tla_jar

TLA_DIR = ROOT / "specs/tla"
NEGATIVE_DIR = TLA_DIR / "negative"
TIMEOUT_S = 600

INVARIANT = 12
ACTION_OR_TEMPORAL = 13

FACTORED = ("GP03_LockOrder", "GP03_SchedulerBlock", "GP03_SealClient")

CONTROLS: dict[str, tuple[int, str]] = {
    "GP03_LockOrder_fallback_late_lock": (INVARIANT, "Invariant NoDeadlock is violated."),
    "GP03_LockOrder_fallback_no_progress": (ACTION_OR_TEMPORAL, "Temporal property AllCommit was violated."),
    "GP03_LockOrder_witness_args_contention": (
        INVARIANT,
        "Invariant NeverArgsAcceptWaitsOnInbound is violated.",
    ),
    "GP03_SchedulerBlock_block_rollback_order": (
        ACTION_OR_TEMPORAL,
        "Action property DurableBlockBeforeNotify is violated.",
    ),
    "GP03_SchedulerBlock_block_rollback_retry": (
        ACTION_OR_TEMPORAL,
        "Temporal property QueuedResolves was violated.",
    ),
    "GP03_SchedulerBlock_block_rollback_send": (INVARIANT, "Invariant NoBlockedSealSent is violated."),
    "GP03_SchedulerBlock_witness_restored_after_lost_notice": (
        INVARIANT,
        "Invariant NeverRestoredAfterLostNotice is violated.",
    ),
    "GP03_SchedulerBlock_witness_reviewed_reseal_sent": (
        INVARIANT,
        "Invariant NeverReviewedResealSent is violated.",
    ),
    "GP03_SealClient_any_sealer": (INVARIANT, "Invariant OnlySealerControls is violated."),
    "GP03_SealClient_cache_adopt": (ACTION_OR_TEMPORAL, "Action property NoCanceledRevival is violated."),
    "GP03_SealClient_restored_stops": (
        ACTION_OR_TEMPORAL,
        "Action property NoStuckRestoredReopen is violated.",
    ),
    "GP03_SealClient_witness_adopt": (INVARIANT, "Invariant NeverAdopt is violated."),
    "GP03_SealClient_witness_canceled_cache_stopped": (
        INVARIANT,
        "Invariant NeverCanceledCacheStopped is violated.",
    ),
    "GP03_SealClient_witness_foreign_seal_opened": (
        INVARIANT,
        "Invariant NeverForeignSealOpened is violated.",
    ),
    "GP03_SealClient_witness_restored_reopen": (
        ACTION_OR_TEMPORAL,
        "Action property NeverRestoredReopen is violated.",
    ),
    "GP03_SealedSend_ack_any_revision": (ACTION_OR_TEMPORAL, "Action property NoForeignAck is violated."),
    "GP03_SealedSend_agent_patch_unseals": (INVARIANT, "Invariant NoSilentUnseal is violated."),
    "GP03_SealedSend_auto_ignores_window": (
        ACTION_OR_TEMPORAL,
        "Action property UndoWindowHonored is violated.",
    ),
    "GP03_SealedSend_blind_queued_write": (INVARIANT, "Invariant QueuedImmutable is violated."),
    "GP03_SealedSend_blind_write_no_recheck": (INVARIANT, "Invariant NoGhostSend is violated."),
    "GP03_SealedSend_inbound_stales_sent": (ACTION_OR_TEMPORAL, "Action property SentTerminal is violated."),
    "GP03_SealedSend_no_idempotency": (INVARIANT, "Invariant NoGhostSend is violated."),
    "GP03_SealedSend_no_inbound_guard": (INVARIANT, "Invariant NoGhostSend is violated."),
    "GP03_SealedSend_no_recovery": (ACTION_OR_TEMPORAL, "Temporal property QueuedResolves was violated."),
    "GP03_SealedSend_no_row_lock": (INVARIANT, "Invariant NoGhostSend is violated."),
    "GP03_SealedSend_no_seal_cancel_bump": (
        ACTION_OR_TEMPORAL,
        "Action property NoCrossSealEffect is violated.",
    ),
    "GP03_SealedSend_no_tx_fairness": (ACTION_OR_TEMPORAL, "Temporal property TxResolves was violated."),
    "GP03_SealedSend_poison_retry": (ACTION_OR_TEMPORAL, "Temporal property QueuedResolves was violated."),
    "GP03_SealedSend_recovery_any_revision": (
        ACTION_OR_TEMPORAL,
        "Action property NoCrossSealEffect is violated.",
    ),
    "GP03_SealedSend_replay_without_revision": (
        ACTION_OR_TEMPORAL,
        "Action property NoCrossSealEffect is violated.",
    ),
    "GP03_SealedSend_stale_replay_unseals": (INVARIANT, "Invariant NoSilentUnseal is violated."),
    "GP03_SealedSend_witness_auto_waits": (INVARIANT, "Invariant NeverAutoWaits is violated."),
    "GP03_SealedSend_witness_duplicate_ack": (INVARIANT, "Invariant NeverDuplicateAck is violated."),
    "GP03_SealedSend_witness_force_refused": (INVARIANT, "Invariant NeverForceRefused is violated."),
    "GP03_SealedSend_witness_late_refused_on_sent": (
        INVARIANT,
        "Invariant NeverLateRefusedOnSent is violated.",
    ),
    "GP03_SealedSend_witness_recover_adopt": (INVARIANT, "Invariant NeverRecoverAdopt is violated."),
    "GP03_SealedSend_witness_sent": (INVARIANT, "Invariant NeverSent is violated."),
    "GP03_SealedSend_witness_stale_cancel": (INVARIANT, "Invariant NeverStaleCancel is violated."),
    "GP03_SealedSend_witness_stale_force": (INVARIANT, "Invariant NeverStaleForce is violated."),
    "GP03_SealedSend_witness_tx_open": (INVARIANT, "Invariant NeverTxOpen is violated."),
}


def suite_errors(declared: set[str], found: set[str]) -> list[str]:
    errors: list[str] = []
    if not declared:
        errors.append("no negative or witness controls are declared")
    if not found:
        errors.append(f"no .cfg files in {NEGATIVE_DIR.relative_to(ROOT)}")
    errors += [f"declared control is missing: {name}.cfg" for name in sorted(declared - found)]
    errors += [f"undeclared control config: {name}.cfg" for name in sorted(found - declared)]
    return errors


def spec_for(name: str) -> Path:
    matches = [tla for tla in TLA_DIR.glob("*.tla") if name.startswith(f"{tla.stem}_")]
    if len(matches) != 1:
        raise SystemExit(f"{name}: expected one spec named by its prefix, found {len(matches)}.")
    return matches[0]


def run(jar: Path, spec: Path, cfg: Path) -> tuple[int, str | None]:
    """TLC exit code and its first `Error:` line, or (-1, reason) on timeout."""
    with tempfile.TemporaryDirectory(prefix="tlc-neg-") as meta_dir:
        try:
            proc = subprocess.run(
                [
                    "java",
                    "-Xmx512m",
                    "-XX:+UseParallelGC",
                    "-cp",
                    str(jar),
                    "tlc2.TLC",
                    "-workers",
                    "1",
                    "-deadlock",
                    "-cleanup",
                    "-noGenerateSpecTE",
                    "-metadir",
                    meta_dir,
                    "-config",
                    str(cfg.relative_to(spec.parent)),
                    spec.name,
                ],
                capture_output=True,
                text=True,
                cwd=str(spec.parent),
                timeout=TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            return -1, f"timed out after {TIMEOUT_S} s"
    lines = (line.strip() for line in (proc.stdout + proc.stderr).splitlines())
    return proc.returncode, next((line for line in lines if line.startswith("Error:")), None)


def main() -> int:
    found = {cfg.stem for cfg in NEGATIVE_DIR.glob("*.cfg")}
    errors = suite_errors(set(CONTROLS), found)
    if errors:
        for error in errors:
            print(f"negative suite: {error}", file=sys.stderr)
        return 2
    jar = ensure_tla_jar()
    failures: list[str] = []
    for name in FACTORED:
        spec = TLA_DIR / f"{name}.tla"
        exit_code, first_error = run(jar, spec, TLA_DIR / f"{name}.cfg")
        if exit_code == 0 and first_error is None:
            print(f"ok {name}: passes")
        else:
            failures.append(f"{name}: expected exit 0, got {exit_code} {first_error!r}")
    for name, (code, message) in sorted(CONTROLS.items()):
        cfg = NEGATIVE_DIR / f"{name}.cfg"
        exit_code, first_error = run(jar, spec_for(name), cfg)
        if exit_code == code and first_error == f"Error: {message}":
            print(f"ok {name}: {exit_code} {message}")
        else:
            failures.append(f"{name}: expected {code} 'Error: {message}', got {exit_code} {first_error!r}")
    for failure in failures:
        print(failure, file=sys.stderr)
    if failures:
        return 1
    print(f"Verified {len(FACTORED)} factored TLA+ models and {len(CONTROLS)} negative and witness configs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
