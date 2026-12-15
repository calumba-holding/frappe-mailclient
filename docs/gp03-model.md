# GP-03 sealed send model

`specs/tla/GP03_SealedSend.tla` models one persisted `Mail Draft` from creation to the Frappe `Email Queue` handoff. SMTP delivery by the Email Queue worker is out of scope.

The model states the target policy for sealed send. Three small factored models cover what it abstracts away: the scheduler block and its notification, which composer may adopt a queued seal, and row-lock order. See [Factored models](#factored-models). The code at `589988f` does not meet all of it. The uncommitted working tree closes most gaps. [Code divergences](#code-divergences) lists each gap, its status, and the negative config that reproduces it.

## Abstraction

| Variable | Code | Abstraction |
| --- | --- | --- |
| `st` | `Mail Draft.draft_state` (committed) | `absent`, `proposed`, `editing`, `queued_undo`, `sent`, `stale` |
| `tx` | open `release_sealed_draft` transaction holding the row lock | `sending` exists only inside it, so `st` stays `queued_undo` until commit |
| `creator` | `actor_kind` / `owner_user` | `human` or `agent` |
| `sealed` | `sealed_by` | `none`, `human`, `agent` |
| `sealOk` | `sealed_sha256 = payload_sha256` | hashes are abstract, so edits are unbounded |
| `behind` | thread `inbound_rev` differs from draft `base_inbound_rev` | inbound replies are unbounded |
| `due` | `send_after <= now` | undo clock |
| `claim` | foreign active `drafting` claim on the thread | `none`, `other` |
| `grant` | sealer passes `assert_account_access(require_outgoing=True)` | revocable and restorable |
| `review` | stale draft needs human review | no schema field yet |
| `replay` | a desktop outbox upsert captured offline, not yet replayed | |
| `handoffs` | `Communication` + `Email Queue` rows created | |
| `cmd` | one delayed human command in flight: Undo Send (`cancel`), Send now (`force_immediate`, `force`) or the undo-bar timer (unforced release, `auto`) | `none`, `cancel`, `force`, `auto` |
| `cmdGap` | `draft_revision` minus the request's `expected_draft_revision` | `0`, `1`, `2` (2 or more). Every transition bumps by exactly one, so the gap only grows |
| `cmdSeal` | ghost: whether any seal happened after the request was captured | `same`, `other` |
| `viaCmd` | ghost: the last step delivered a delayed request | |
| `lost` | a client holding a seal it did not get an answer for: a lost seal answer, or a new client that listed the queued draft, possibly from a cache | `none`; `exact` while the draft's revision is still the seal's (`saved + 1`); `moved` after any bump |
| `lostSeal` | ghost: whether any seal happened since `lost` was taken | `same`, `other` |
| `unsealedBy`, `sendOk`, `lastEvent` | ghost variables | record who cleared a live seal, whether every handoff was valid, and the last event |

`draft_revision` is not stored as a number. `CmdTrack` adds one to `cmdGap` (saturating at 2) on every event in `RevBumps`, and moves `lost` from `exact` to `moved`. In the working tree, `_apply_transition` bumps the revision on every committed transition, so `RevBumps` holds the applied human and agent writes, `HumanSeal`, `AgentSeal`, `Cancel`, `InboundStale` (`inbound`), `SchedRejectPermanent` (`block`) and `TxCommit` (`release`). Rejected calls and an `Inbound` that finds no live draft change nothing and do not bump. When `cmd = "none"`, `cmdGap` and `cmdSeal` are pinned to `0` and `same`, and when `lost = "none"`, `lostSeal` is pinned to `same`, to keep the state space small.

A request carries the revision the client read when it captured it. `CmdCapture` is the seal answer. A client without that answer goes through `SealLost` and `Recover`. It holds the seal's draft ID, sealer, hash and the saved revision before the seal. `recheckedSeal` in `frontend/src/policy/composerSend.ts` adopts only a `queued_undo` row with the same ID, sealer and hash at exactly `saved + 1`. A reopened queued draft starts in `checking` at the listed revision itself, with no saved revision (`initialComposerSend`). `verifySeal` then reads the live thread with `get_conversation` and adopts only if the live row still has that revision, sealer and hash. Every transition bumps the revision, so a cached listing of seal A never adopts a later seal B. The target also opens the reopen for editing when the live row is that seal undone and untouched: `editing` at the listed revision + 1, which only Undo produces (`isCanceledSeal`). The code does not do this yet, see gap 13. In the model, `Recover` adopts only while `lost = "exact"`, which means no transition happened since the seal. Otherwise the client gets `sealFailed` or `stale` and holds no command.

Exact recovery covers thread-backed drafts only. `checkSeal` and the Check status button need the save's `threadId`, because the live read is `get_conversation`. A standalone draft or a forward (the forward composer starts with no thread) has no Check status. A lost seal answer leaves it in `unconfirmed` until the user closes the sheet, and reopening a queued standalone draft opens `stopped`. The model's `Recover` describes the thread-backed path.

The seal call is versioned too. The composer sends `seal_and_send` with `expected_draft_revision` set to the saved revision and `expected_payload_sha256` set to the saved hash. The server compares the revision under the row lock (`_assert_expected_revision`), so a seal of an older save fails with `STALE_REVISION` even when a later save has the same payload. The model has no revision on the seal request. `HumanSeal` seals the current payload atomically.

The server checks the revision under the row lock before anything else in release and cancel (`_assert_expected_revision`). On a `queued_undo` row it needs `expected = draft_revision`. On a `sent` row it needs `expected + 1 = draft_revision`, the revision of the seal whose release made the row `sent`, because release is the one bump out of that seal. Only then does release answer `already_sent`. A cancel at that revision reaches the state check and is refused as not queued. Any other revision is a stale revision. So a request captured at seal A, after Undo, a reseal B and the send of B, gets `StaleRevision`, not `already_sent` (gap 3 or more). A true retry of B's release after its answer was lost gets `already_sent` (gap 1).

`discarded` is in the `draft_state` select options, but no code path writes it, so the model leaves it out.

The row lock stands for `SELECT ... FOR UPDATE` in release and cancel, plus the row UPDATE that every other writer of the draft performs. While a release transaction is open, other draft writes and inbound staling wait (`RowFree`).

## Events

| Event | Legal outcome | Rejected outcome |
| --- | --- | --- |
| `HumanCreate`, `AgentCreate` | `editing` / `proposed` | |
| `HumanUpsert`, `OfflineReplay` | from `proposed`, `editing`, `stale`: `editing`, rebased, review cleared | on `queued_undo`, `sent`, `absent`: no change |
| `HumanPatch` | content change, no rebase, state kept | same as upsert |
| `AgentUpsert` | own agent draft: `proposed`, rebased; otherwise a proposal with no draft change | on `queued_undo`, `sent`: denied |
| `AgentPatch` | applied or proposed, state kept | on `queued_undo`, `sent`: denied |
| `HumanSeal` | from `editing`/`proposed` with no reply behind, no foreign claim, grant held: `queued_undo`, undo window 0 to 60 s, revision bumped | `stale` (reseal guard), behind, foreign claim, no grant |
| `AgentSeal` | only with `AllowAgentSeal = TRUE` (broken control) | denied |
| `Cancel` | sealer on `queued_undo`: `editing`, seal cleared, revision bumped | other states; non-sealer and agent cancel denied |
| `CmdCapture` | on `queued_undo` with no request in flight: a delayed `cancel`, `force` or `auto` request carrying the current revision | |
| `SealLost` | on `queued_undo` with no request in flight: a client holds the seal without its answer (`lost = "exact"`) | |
| `Recover` | `queued_undo` and `lost = "exact"`: `RecoverAdopt`, a request at the current revision on behalf of that seal | otherwise `RecoverStale`: no request |
| `CmdDeliver` | gap 0: runs `Cancel`, `ForceRelease` or `AutoRelease`. The request may stay in flight as any kind with the same revision, as a client in `failed` or after `waiting_undo_window` retries | gap 1 on `sent`: `ForceAlreadySent` / `AutoAlreadySent`, or `CancelRejectedState`. Any other gap: `CancelStaleRevision`, `ForceStaleRevision`, `AutoStaleRevision`. No change |
| `Tick` | `due` becomes TRUE | |
| `Inbound` | live draft becomes `stale` (`InboundStale`), seal cleared, review set, revision bumped | no live draft: `Inbound`, no change |
| `ClaimAcquire`, `ClaimExpire`, `GrantRevoke`, `GrantRestore` | environment | |
| `SchedBegin`, `SchedPermanent`, `SchedTransient` | scheduler (`via="system"`) on a due draft with a valid seal: open tx | invalid seal: blocked to `stale`, seal cleared, review set, revision bumped, committed in one step. Foreign claim: transient, no change. The code does not meet the one-step commit, see [the block rollback counterexample](#block-rollback-on-notification-failure) |
| `ForceRelease` (Send now), `AutoRelease` (timer) | human release with a valid seal: open tx. `ForceRelease` ignores the undo window, `AutoRelease` needs `due` | `AutoRelease` before `due`: `AutoWaitingUndoWindow`. Invalid seal: `ForceRefused` / `AutoRefused`, the error is raised and the draft stays `queued_undo`. Foreign claim: `*Collision`. `sent`: `*AlreadySent`. Other states: `*NotQueued`. Agent release denied |
| `TxCommit` | `sent`, one handoff, revision bumped | |
| `TxRollback` | transient DB fault, no change | |

Permanent rejection means the release validation fails on a fact a retry cannot fix: a non-human seal, a seal hash mismatch, a reply behind the base, or a revoked grant. Only the scheduler turns it into `block`. A human Send now or timer release on the same seal gets the error and the draft stays `queued_undo` until the scheduler blocks it or the human undoes it. A foreign drafting claim is transient because claims expire.

## Properties

Safety invariants, all checked in `GP03_SealedSend.cfg`:

- `NoGhostSend`. At most one handoff, and every handoff came from a human seal over the current payload with no reply behind.
- `HumanSealOnly`. No seal other than a human seal.
- `QueuedImmutable`. A `queued_undo` draft keeps a matching live seal and no reply behind.
- `NoSilentUnseal`. A live seal is cleared only by the sealer's Undo, an inbound stale, or a permanent release rejection. A stale draft is flagged for review and holds no seal. A seal exists exactly in `queued_undo` and `sent`.
- `SendingIsTransactional`. An open release tx sits on a committed `queued_undo` row, and only one at a time.
- `SentTerminal` (action property). `sent` never changes.
- `NoCrossSealEffect` (action property). A delivered delayed request changes `st`, `sealed` or `tx` only if no seal happened since it was captured. This is X1 from `docs/state-machines/README.md`: an Undo, Send now or timer release captured at seal A must not cancel or release a later seal B of the same draft, sender and hash.
- `NoForeignAck` (action property). A delivered request gets `ForceAlreadySent` or `AutoAlreadySent` only if no seal happened since it was captured. `already_sent` tells the client its own seal was handed off, so a late release of seal A must not get it after seal B was sent.
- `UndoWindowHonored` (action property). A release tx opens only on a due draft or by an explicit Send now (`ForceBegin`). The timer's unforced release waits.

Liveness under `Spec`:

- `QueuedResolves`. `queued_undo` leads to `sent`, `stale`, or `editing`.
- `TxResolves`. An open release tx ends.

Fairness assumptions, stated in `Fairness`:

- `WF(Tick)`. The undo clock advances.
- `WF(ClaimExpire)`. Foreign drafting claims expire.
- `SF(SchedBegin)` and `SF(SchedPermanent)`. The scheduler keeps running, so a release or a permanent rejection that keeps becoming possible eventually happens.
- `SF(TxCommit)`. Transient DB faults do not recur forever. This is the eventual recovery assumption.

Humans and agents get no fairness. A draft may wait forever in `editing`, `proposed`, or `stale`.

`QueuedResolves` rests on the scheduler, not on the human: manual refusals change nothing, so a revoked grant leaves the draft `queued_undo` until `SchedPermanent` runs. `TxResolves` rests on `SF(TxCommit)` (or, in `SpecNoRecovery`, weak fairness on commit-or-rollback). The `no_tx_fairness` control drops both and shows a tx can stay open forever.

Deadlock checking is weak evidence here, because claim and grant events are always enabled. The liveness properties carry the progress claim. No action bounds retries, edits, or inbound replies.

## Results

TLC2 `2026.12.11.044615 (rev 308bdb6)` from `.cache/tla2tools.jar` (SHA-256 `f2f243b0...e22a`, the cached jar `scripts/ensure-tla.sh` verifies), `-Xmx512m`.

| Config | Flags | Result | States generated / distinct |
| --- | --- | --- | --- |
| `GP03_SealedSend.cfg` | `-deadlock`, 2 workers | exit 0, depth 16, 20 s, 656 MB peak RSS | 1,222,361 / 76,689 |
| `GP03_SealedSend.cfg` | `-deadlock`, 1 worker (as `scripts/verify_specs.py`) | exit 0, 30 s | 1,222,361 / 76,689 |
| `GP03_SealedSend_broken.cfg` | `-deadlock`, 1 worker | exit 12, `Invariant HumanSealOnly is violated.` (HumanCreate, AgentSeal) | 19 / 19 |

These counts come from the run recorded when the table was written. They were not rerun for this correction. The earlier round's state dump reached all 52 `lastEvent` values then produced under `Bug = "none"`. This round adds `SealLost`, `RecoverAdopt` and `RecoverStale`; the witnesses below show `RecoverAdopt`, a duplicate `ForceAlreadySent` and a late `ForceStaleRevision` on `sent` are reachable. The dump was not rerun.

The revision gap and seal recovery grow the passing state space from 58,785 to 76,689 distinct states. Counts of violating runs depend on the worker count because TLC stops at the first violation. The counts below are from 1 worker.

### Negative and witness configs

These live in `specs/tla/negative/`. `scripts/verify_negative_specs.py` first runs the passing config of each factored model in `FACTORED` and needs exit 0. It then declares every control in `CONTROLS`: its config name, TLC exit code and first `Error:` line. `make check`, `make specs`, the CI workflow and the release workflow run it right after `scripts/verify_specs.py`. It exits 2 with a `negative suite:` line for each problem when the directory is empty, a declared config is missing, or an undeclared config exists. It exits 1 when any config's exit code or first `Error:` line differs from the declaration, which catches a parse error, a config error, a timeout (600 s), a fixed bug that no longer violates (exit 0), and another property's violation. The 3 factored models and all 40 controls took 83 s wall time together on the last run (1 worker, 512 MB heap each, sequential, cached pinned jar, offline). The `GP03_SealClient` passing config is 58 s of that.

Each negative sets one `Bug` (or a weaker fairness spec) and checks one property.

| Config (`GP03_SealedSend_<name>.cfg`) | Fault | Exit, caught by | Counterexample (`lastEvent`) | States gen / distinct |
| --- | --- | --- | --- | --- |
| `blind_queued_write` | a write to `queued_undo` changes the payload but keeps the seal | 12, `QueuedImmutable` | HumanCreate, HumanSeal, HumanUpsertBlind | 197 / 85 |
| `blind_write_no_recheck` | same, and release skips the hash recheck | 12, `NoGhostSend` | HumanCreate, HumanSeal, HumanUpsertBlind, ForceBegin, TxCommit | 5,873 / 1,510 |
| `stale_replay_unseals` | upsert, patch, or stale offline replay on `queued_undo` applies and drops the seal | 12, `NoSilentUnseal` | HumanCreate, HumanSeal, HumanUpsert | 197 / 85 |
| `agent_patch_unseals` | agent block patch on `queued_undo` drops the seal | 12, `NoSilentUnseal` | HumanCreate, HumanSeal, AgentPatch | 200 / 88 |
| `no_row_lock` | release, cancel and writers do not serialise on the row | 12, `NoGhostSend` | HumanCreate, HumanSeal, ForceBegin, Cancel, TxCommit | 10,944 / 1,731 |
| `no_idempotency` | release does not check for `sent` | 12, `NoGhostSend` | HumanCreate, HumanSeal, ForceBegin, TxCommit, ForceBegin, TxCommit | 27,581 / 4,709 |
| `no_inbound_guard` | inbound does not stale and release skips the inbound check | 12, `NoGhostSend` | HumanCreate, HumanSeal, Inbound, ForceBegin, TxCommit | 6,368 / 1,620 |
| `inbound_stales_sent` | inbound staling also applies to `sent` | 13, `SentTerminal` (action) | HumanCreate, HumanSeal, ForceBegin, TxCommit, InboundStale | 6,617 / 1,693 |
| `auto_ignores_window` | the timer's unforced release ignores `send_after` | 13, `UndoWindowHonored` (action) | HumanCreate, HumanSeal (not due), AutoBegin | 211 / 98 |
| `replay_without_revision` | a delayed request is applied without comparing its revision | 13, `NoCrossSealEffect` (action) | HumanCreate, HumanSeal, CmdCapture (force), Cancel, HumanSeal, CmdDeliver as ForceBegin | 29,880 / 4,791 |
| `no_seal_cancel_bump` | only payload writes bump `draft_revision`, as at `589988f` | 13, `NoCrossSealEffect` (action) | HumanCreate, HumanSeal, CmdCapture (force), Cancel, HumanSeal, CmdDeliver as ForceBegin | 28,084 / 4,798 |
| `ack_any_revision` | release answers `already_sent` on any `sent` row before comparing the revision, as in round 1 | 13, `NoForeignAck` (action) | HumanCreate, HumanSeal, CmdCapture (force), Cancel, HumanSeal, ForceBegin, TxCommit, CmdDeliver as ForceAlreadySent | 180,347 / 20,859 |
| `recovery_any_revision` | seal recovery adopts any `queued_undo` row with the same ID, sealer and hash, ignoring `saved + 1` | 13, `NoCrossSealEffect` (action) | HumanCreate, HumanSeal, SealLost, Cancel, HumanSeal, RecoverAdopt (force), CmdDeliver as ForceBegin | 83,474 / 11,462 |
| `poison_retry` | the scheduler rolls back a permanent rejection and retries | 13, `QueuedResolves` (temporal) | AgentCreate, HumanSeal, GrantRevoke, CmdCapture, SchedRejectRolledBack, then a loop in `queued_undo` | 337,554 / 30,524 |
| `no_recovery` | `SpecNoRecovery`: weak fairness on commit-or-rollback only | 13, `QueuedResolves` (temporal) | HumanCreate, HumanSeal, CmdCapture, ClaimAcquire, AgentReleaseDenied, CancelDeniedAgent, ClaimExpire, SchedBegin, TxRollback, ClaimAcquire, then a loop | 313,823 / 31,653 |
| `no_tx_fairness` | `SpecNoTxFairness`: no fairness on ending a release tx | 13, `TxResolves` (temporal) | HumanCreate, OfflineCapture, HumanSeal, CmdCapture, Cancel, HumanSeal, SchedBegin, GrantRevoke, then a loop with the tx open | 415,944 / 38,252 |

Each witness checks an invariant that must be violated under `Bug = "none"`. It shows the guarded situation is reachable, so the property that guards it is not vacuous.

| Config | Invariant | Shows | Trace (`lastEvent`) | States gen / distinct |
| --- | --- | --- | --- | --- |
| `witness_tx_open` | `NeverTxOpen` | a release tx opens (`TxResolves`, `SendingIsTransactional`) | HumanCreate, HumanSeal, ForceBegin | 209 / 97 |
| `witness_sent` | `NeverSent` | `sent` is reached (`SentTerminal`) | HumanCreate, HumanSeal, ForceBegin, TxCommit | 1,343 / 435 |
| `witness_stale_cancel` | `NeverStaleCancel` | a stale Undo is refused | HumanCreate, HumanSeal, CmdCapture (cancel), Cancel, CancelStaleRevision | 7,099 / 1,784 |
| `witness_stale_force` | `NeverStaleForce` | a stale Send now is refused | HumanCreate, HumanSeal, CmdCapture (force), Cancel, ForceStaleRevision | 6,787 / 1,749 |
| `witness_force_refused` | `NeverForceRefused` | a manual refusal leaves `queued_undo` | HumanCreate, HumanSeal, GrantRevoke, ForceRefused | 1,330 / 422 |
| `witness_auto_waits` | `NeverAutoWaits` | the timer release waits for the undo window | HumanCreate, HumanSeal, AutoWaitingUndoWindow | 210 / 98 |
| `witness_duplicate_ack` | `NeverDuplicateAck` | a true duplicate release gets `already_sent` (`NoForeignAck` is not vacuous) | HumanCreate, HumanSeal, ForceBegin, CmdCapture (force), TxCommit, CmdDeliver as ForceAlreadySent | 27,667 / 4,715 |
| `witness_late_refused_on_sent` | `NeverLateRefusedOnSent` | the round-2 scenario: a release captured at seal A, delivered after Undo, reseal B and the send of B, gets a stale revision | HumanCreate, HumanSeal, CmdCapture (force), Cancel, HumanSeal, ForceBegin, TxCommit, CmdDeliver as ForceStaleRevision | 180,348 / 20,860 |
| `witness_recover_adopt` | `NeverRecoverAdopt` | seal recovery adopts the exact seal | HumanCreate, HumanSeal, SealLost, RecoverAdopt | 1,459 / 513 |

Invariant configs exit 12 with `Invariant <name> is violated.`. Action properties exit 13 with `Action property <name> is violated.`. Temporal properties exit 13 with `Temporal property <name> was violated.`.

The inbound, block and release bumps are not load-bearing for `NoCrossSealEffect` or `NoForeignAck`. Any path back to `queued_undo` passes a seal, and the seal bump alone makes every earlier request stale. They are in `RevBumps` because the code bumps there, and they make a request captured before an inbound stale or a block fail as stale rather than on state. The release bump also makes gap 1 on `sent` mean "this seal was sent", which is what lets a true duplicate get `already_sent`. The `no_seal_cancel_bump` control shows that dropping the transition bumps breaks the property.

`specs/drift-lock.json` locks the main and broken cfgs that `specs/golden-paths.json` names, plus every GP-03 `owner_files` entry. That list includes the factored models' `.tla` files and passing `.cfg` files, so editing one fails the drift check until the lock is refreshed. `scripts/guard.py` lists both JSON files and `scripts/verify_specs.py` in `PROTECTED_GUARD_PATHS`, but nothing reads that constant. The guard only checks that every registered file exists. The negative configs are not in the drift lock. Their expectations sit in `CONTROLS` in the runner, which `make check`, CI and the release workflow run.

## Commands

All runs are offline, with the metadir in a temporary directory.

```sh
JAR=/Users/lana/projects/frappe-mailclient/.cache/tla2tools.jar   # or <repo>/.cache/tla2tools.jar
cd specs/tla
java -Xmx512m -XX:+UseParallelGC -cp "$JAR" tlc2.TLC -workers 2 -cleanup -noGenerateSpecTE \
  -metadir "$(mktemp -d /tmp/gp03.XXXX)" -config GP03_SealedSend.cfg GP03_SealedSend.tla
# broken control: -config GP03_SealedSend_broken.cfg
# negatives:      -config negative/GP03_SealedSend_<name>.cfg
# action coverage: add -coverage 60
```

All negative and witness configs, with their expectations checked:

```sh
uv run python scripts/verify_negative_specs.py
```

## Factored models

Each factored model checks one blocker that `GP03_SealedSend` abstracts away. Each has a passing config in `specs/tla/` that `scripts/verify_negative_specs.py` runs, and negative controls that set one `Bug` and reproduce the defect. Their `.tla` and passing `.cfg` files are GP-03 `owner_files` in `specs/golden-paths.json`, next to `proposals.py` (the proposal lock order `GP03_LockOrder` models) and `framework.py` (the hooks that pass `TransactionLostError` on). `specs/drift-lock.json` has not been refreshed for them yet, so `verify_specs.py` reports drift for each until `--update-lock` runs.

| Model | Passing config: properties | States gen / distinct, depth |
| --- | --- | --- |
| `GP03_SchedulerBlock` | `NoBlockedSealSent`, `DurableBlockBeforeNotify`, `QueuedResolves` | 299 / 144, 12 |
| `GP03_SealClient` | `OnlySealerControls`, `AdoptOnlyLive`, `NoCanceledRevival`, `NoStuckRestoredReopen` | 11,449,776 / 648,206, 22, 58 s, 516 MB peak RSS |
| `GP03_LockOrder` | `NoDeadlock`, `AllCommit` | 668 / 520, 12 |

All runs: 1 worker, `-Xmx512m`, `-deadlock`, metadir under `/tmp`.

### Scheduler block (`GP03_SchedulerBlock`)

Scope. One draft, one sealer, seal ids `1..MaxSeals` (2). The draft starts `queued` with seal 1 and is always due. The grant revokes and restores at any time. The scheduler sends on a held grant and blocks on a revoked one. The human may Undo, review a stale draft (reopen and save) and seal again with a fresh id. `blocked` is a ghost set of seal ids the scheduler decided to block, kept even if the block rolls back.

Target (`Bug = "none"`). `SchedBlock` commits `stale` and clears the seal. The notification then runs in its own transaction. `NotifyFail` rolls back only the notification.

Assumptions. A notification may fail forever, so only an attempt is fair (`WF(NotifyOk \/ NotifyFail)`). The scheduler has strong fairness on send and block. Humans and grant changes get none. Human Send now refusals change nothing and are left out, as in the main model.

- `NoBlockedSealSent`. A seal the scheduler once blocked is never handed off. Only a reviewed reseal can send.
- `DurableBlockBeforeNotify` (action). A notification is attempted only when the seal it reports is no longer live in the committed row.
- `QueuedResolves`. `queued` leads to another state.

| Config | Fault | Exit, caught by | Trace (`lastEvent`) | States gen / distinct |
| --- | --- | --- | --- | --- |
| `block_rollback_send` | block and notification share one transaction, as in the working tree | 12, `NoBlockedSealSent` | SchedBlock, GrantRestore, NotifyFail (rolls back the block), SchedSend | 43 / 31 |
| `block_rollback_retry` | same | 13, `QueuedResolves` (temporal) | SchedBlock, NotifyFail, then a SchedBlock / NotifyFail loop | 222 / 116 |
| `block_rollback_order` | same | 13, `DurableBlockBeforeNotify` (action) | SchedBlock, NotifyOk with the block uncommitted | 13 / 10 |
| `witness_restored_after_lost_notice` | none | 12, `NeverRestoredAfterLostNotice` | SchedBlock, GrantRestore, NotifyFail: the defect's situation is reachable and stays safe | 25 / 19 |
| `witness_reviewed_reseal_sent` | none | 12, `NeverReviewedResealSent` | SchedBlock, GrantRestore, NotifyOk, HumanReview, HumanSeal, SchedSend: a reviewed reseal still sends | 106 / 62 |

### Seal adoption (`GP03_SealClient`)

Scope. One draft row (`st`, `rev`, `sealer`) and three composer clients: `a` and `b` belong to `u1` (two tabs, or web and desktop), `c` to `u2`. Each client has a cached listing, the in-memory `detailCache` backed by the desktop SQLite store. `seen` is a ghost set of every row value so far. `Refresh` copies the current row into a cache. `LateRead` is a SQLite read that started before a newer write and lands after it (`applyOfflineSnapshot` and `reloadFromSqlite`, both through `fromSqlite`). It offers any earlier or later row value. `fromSqlite` keeps the cached draft when its `draft_revision` is higher than the read's, so a read of an older revision changes nothing (`LateReadKept`) and only a newer one replaces the cache. A successful Undo writes the restored row into the undoing client's cache, as `undoSend` does through `rememberSavedDraft`, in memory and through `OfflineDb::merge_saved_draft`. `Open` reads the cache, as `initialComposerSend` does. `Verify` is the live `get_conversation` read in `verifySeal`, then `recheckedSeal`. Undo and release reach the server with `expected_draft_revision`, and the server refuses a non-sealer or a moved revision, as `cancel_queued_send` and `_release_sealed_draft` do. `MaxRev` is 6. `canceled` is a ghost set of revisions whose seal was undone. `undid[x]` is the revision of the restored draft that client `x`'s own Undo wrote to its cache in this session. Every write bumps the revision, so `OwnRestored(x)`, `undid[x] = row.rev`, means the row is still that restored draft, unchanged. `kept[x]` records that a late read of the undone seal reached `x` while `OwnRestored(x)` held and was kept out.

Target (`Bug = "none"`). A listed queued draft sealed by another user opens read-only (`stopped`). One sealed by the current user opens `checking`. The live read adopts it only if the row is still queued at that revision by that sealer. Any other live row stops it (`VerifyStale`), including the seal's own restored draft: a listed seal has no saved revision, so `recheckedSeal` answers `stale`. That stop is intended for a listing that another tab holds. The undoing client never reaches it for its own unchanged restored draft, because its cache keeps the higher revision and `Open` lands `editing` straight away. A queued composer cannot close (`composerCanClose`).

- `OnlySealerControls`. A client holds the undo timer, Undo and Send now only for its own user's seal.
- `AdoptOnlyLive` (action). Adoption happens only at a step where the row is queued at the adopted revision by the adopted sealer.
- `NoCanceledRevival` (action). An adopted revision was never canceled.
- `NoStuckRestoredReopen` (action). For a client whose own Undo in this session wrote the restored draft, a reopen (`closed` or `checking` to `queued` or `stopped`) never happens while the row is still that draft. Other clients may still stop on it.

A client keeps its controls after another client of the same user undoes the seal. That lag is allowed. Its next Undo or release is refused on the revision and leaves it `stopped`.

| Config | Fault | Exit, caught by | Trace (`lastEvent`) | States gen / distinct |
| --- | --- | --- | --- | --- |
| `cache_adopt` | a listed queued draft is adopted from the cache without a live read | 13, `NoCanceledRevival` (action) | OpenEditing, Seal, Undo, LateRead (other tab), AdoptCached | 565 / 310 |
| `any_sealer` | adoption compares the live row with the listing's sealer, not the current user, as `initialComposerSend` before gap 10 closed | 12, `OnlySealerControls` | OpenEditing, Seal (u1), Refresh, OpenChecking (u2), Adopt | 995 / 468 |
| `restored_stops` | a late SQLite read replaces a cached draft with an older revision, as before `fromSqlite` kept the higher one (gap 13). `CONSTRAINT OneComposer` keeps every client but `a` closed, so the trace is the one-tab interleaving | 13, `NoStuckRestoredReopen` (action) | OpenEditing, Seal, Undo (cache gets rev 3), LateRead (cache back to queued rev 2), Close, OpenChecking, VerifyStale | 2,539 / 497 |
| `witness_adopt` | none | 12, `NeverAdopt` | OpenEditing, Seal, Refresh, OpenChecking (other u1 tab), Adopt | 817 / 423 |
| `witness_canceled_cache_stopped` | none | 12, `NeverCanceledCacheStopped` | OpenEditing, Seal, Undo (`a`), LateRead (`b` gets the queued rev 2), OpenChecking (`b`), VerifyStale (`b`): another tab's listing of the canceled seal still stops, as `recheckedSeal` intends | 3,200 / 1,241 |
| `witness_foreign_seal_opened` | none | 12, `NeverForeignSealOpened` | OpenEditing, Seal, Refresh, OpenForeignSeal | 143 / 104 |
| `witness_restored_reopen` | none, `CONSTRAINT OneComposer` | 13, `NeverRestoredReopen` (action) | OpenEditing, Seal, Undo (cache gets rev 3), LateReadKept (queued rev 2 refused), Close, OpenEditing: the same interleaving reopens for editing. The action names the reopening client, its `closed` to `editing` step, `OwnRestored` and `kept`, so it cannot pass without the refused late read | 632 / 191 |

Under `OneComposer`, the undoing client's own cache holds the restored row after Undo, and `Refresh` only brings the current row. `LateRead` is therefore the only way back to a queued listing. `restored_stops` and `witness_restored_reopen` differ only in whether that read replaces the cache or is kept out.

### Lock order (`GP03_LockOrder`)

Scope. Three transactions on one draft `D` and one proposal `P`. `P` is on conversation `T1`. `D` is on `T1` or on `T2` (`sameThread`). Each transaction takes exclusive row locks in sequence and releases them all at commit.

- Inbound sync on `D`'s conversation: conversation, `D`, then the proposals it supersedes.
- Release or the scheduler: conversation, `D`.
- Acceptance of a `draft_patch` proposal: `T1`, then `D`, then `P`. `target` says whether `D` came from the stored `target_draft` (`explicit`) or from `args["draft_id"]` (`args`). The target prelocks the resolved draft in both cases.

`Init` picks `target`, `sameThread` and `scope` nondeterministically, so one run covers all 8 combinations.

Assumptions. `scope = "row"` means the inbound proposal update locks only its own conversation's proposals. `scope = "range"` means it may also wait on `P` on another conversation. This is a conservative stand-in for InnoDB next-key locks on the `thread_id` index, which no MariaDB run confirmed. `decide_proposal` does not check that `args["draft_id"]` is on the proposal's conversation, so the model allows it on `T2`. Every transaction gets weak fairness.

- `NoDeadlock`. Unless every transaction committed, one can take its next lock or commit.
- `AllCommit`. Every transaction commits.

MariaDB detects a cycle and aborts one transaction with a deadlock error. A cycle here therefore means a failed acceptance or inbound sync that must retry, not a hang.

| Config | Fault | Exit, caught by | Trace | States gen / distinct |
| --- | --- | --- | --- | --- |
| `fallback_late_lock` | acceptance prelocks only a stored `target_draft`; on the args fallback `patch_draft_block` locks `D` after `P`, as in the working tree | 12, `NoDeadlock` | `args`, `D` on `T2`, `range`: inbound takes `T2`, `D`; accept takes `T1`, `P`; inbound waits on `P`, accept on `D` | 148 / 132 |
| `fallback_no_progress` | same | 13, `AllCommit` (temporal) | accept takes `T1`, `P`; release runs; inbound takes `T2`, `D`, then both wait forever | 721 / 542 |
| `witness_args_contention` | none | 12, `NeverArgsAcceptWaitsOnInbound` | `args`, `D` on `T2`: inbound takes `T2`, `D`; accept takes `T1` and waits on `D` without holding `P` | 74 / 74 |

On one conversation the fallback order is safe, because both transactions take `T1` first. The cycle needs the args draft on another conversation and a proposal lock range wider than the conversation's own rows. Neither condition is shown to occur in production. The control shows the order is unsafe without them.

## Code divergences

Status against `589988f` and against the uncommitted working tree (`compose.py`, `triage_policy.py`, `conversations.py`, routes and MCP server, `frontend/src/policy/composerSend.ts`, `frontend/src/stores/mail.ts`).

| # | Gap at `589988f` | Reproduced by | Working tree |
| --- | --- | --- | --- |
| 1 | `create_or_update_draft` and `patch_draft_block` accept human writes on `queued_undo` and clear the seal. The desktop outbox replays upserts through the same path | `stale_replay_unseals` | closed: both lock the row and call `transition_draft`, which raises on `human_save` / `human_patch` from `queued_undo` |
| 2 | `patch_draft_block` has no agent or `queued_undo` guard | `agent_patch_unseals` | closed: `agent_patch` from `queued_undo` raises `HumanSealRequiredError` |
| 3 | `process_due_sealed_drafts` rolls back every exception, so a permanent rejection retries forever | `poison_retry` | closed in source: with `via="system"` a permanent rejection applies `block` (`queued_undo` to `stale`, seal cleared) and commits. A queued row with no `send_after` is scanned and blocked the same way. The block commits before its notification (gap 9), so a failing notice no longer brings the `poison_retry` behaviour back; [below](#block-rollback-on-notification-failure) is the historical trace. Human release refusals still raise and keep `queued_undo`, as modelled |
| 4 | inbound staling leaves `sealed_by`, `sealed_sha256` and `send_after` | `NoSilentUnseal` | closed: `invalidate_thread_drafts` locks each draft row and applies `inbound`, which clears the seal fields and bumps the revision |
| 5 | no field records why a draft is stale or that it needs review | none | open: `stale` alone carries the meaning. A dropped seal is recorded only as a `draft_updated` event with `blocked_reason` |
| 6 | seal and cancel keep `draft_revision`, and cancel and release take only the draft ID | `no_seal_cancel_bump`, `replay_without_revision` | closed for versioned callers: every transition bumps the revision, `cancel_queued_send` and `release_sealed_draft` accept `expected_draft_revision` from HTTP and MCP, and the composer sends it on Undo, Send now and the timer release. Callers that omit it keep the unchecked behaviour |
| 7 | (round 1 working tree) release answered `already_sent` for any revision on a `sent` row | `ack_any_revision` | closed: `_assert_expected_revision` runs first and accepts only `expected + 1 = draft_revision` on `sent` |
| 8 | (round 1 working tree) lost seal recovery adopted any queued row with the same sealer and hash | `recovery_any_revision` | closed for thread-backed drafts: `sealedRevision` needs `draft_revision = saved + 1`, and a reopened draft needs the live row at the listed revision. Standalone and forward drafts have no recovery path |
| 9 | (round 2 working tree) `process_due_sealed_drafts` blocks and notifies in one transaction | `block_rollback_send`, `block_rollback_retry`, `block_rollback_order` | closed in source, as `GP03_SchedulerBlock` with `Bug = "none"`: `_release_sealed_draft` returns the notification instead of running it, and `process_due_sealed_drafts` commits the block, then notifies and commits again. `_record_blocked` rolls a failing notice back to its own savepoint and logs it. See [TransactionLostError retry boundary](#transactionlosterror-retry-boundary). No test run is claimed here |
| 10 | (round 2 working tree) `initialComposerSend` and `recheckedSeal` compare the live row with the listed `sealed_by`, never with the current user, so another user's composer adopts the seal with timer, Undo and Send now. The server refuses the release and the Undo | `any_sealer` | closed in source: `initialComposerSend` takes the signed-in user and opens a draft sealed by anyone else as `stopped` |
| 11 | (round 2 working tree) `decide_proposal` prelocks only a stored `target_draft`; the `args["draft_id"]` fallback locks the draft after the proposal | `fallback_late_lock`, `fallback_no_progress` | closed in source, as `GP03_LockOrder` with `Bug = "none"`: `_target_draft` resolves the args fallback before the proposal lock, and acceptance refuses a proposal whose target changed before its lock. **Static**, under the `range` assumption |
| 12 | (regression guard) a reopened queued draft adopted from a cached listing would revive a seal undone in another tab | `cache_adopt` | closed: `initialComposerSend` opens `checking` and `verifySeal` adopts only from a live read. The control guards the regression |
| 13 | (working tree) after a successful Undo, a late SQLite read puts the queued row back in the cache. Undo ends in `editing`, so `closeComposer` does not mark the thread for a live load, and an immediate Reply reopens from that cache. `verifySeal` reads the live row, `editing` at the seal's revision + 1. `recheckedSeal` has no saved revision for a listed seal, so it answers `stale` and the composer stops on an untouched draft | `restored_stops` | closed in source for the undoing session: `undoSend` writes the restored draft to the cache through `rememberSavedDraft`, and `fromSqlite` keeps a cached draft whose revision is higher than the SQLite copy's, so the cache never goes back to the seal and Reply opens `editing`. `recheckedSeal` still stops on a listed seal whose row was undone; that covers another tab's or a cold start's listing and is intended. `GP03_SealClient` with `Bug = "none"` models this, and `witness_restored_reopen` shows the refused late read. No test run is claimed here |

### Block rollback on notification failure

**Synthetic.** A fake store reproduced this trace on the working tree before gap 9 was closed. `GP03_SchedulerBlock` models both orders.

1. A thread-backed draft is `queued_undo` with a valid human seal.
2. The sealer's outgoing grant is revoked.
3. The draft becomes due. `process_due_sealed_drafts` calls `_release_sealed_draft` with `via="system"`. `assert_account_access` fails, so it applies `block`, saves the row as `stale` with the seal cleared and the revision bumped, and calls `_record_blocked`.
4. `_record_blocked` writes the `draft_updated` event with `record_event`. That write raises.
5. The scheduler loop catches the exception and calls `frappe.db.rollback()`. The block rolls back. The draft is `queued_undo` again with the original seal and revision.
6. The grant is restored.
7. The next scan releases the draft. It sends with the original seal, long after its undo window, and no client was told it was blocked.

The main model assumes that `SchedRejectPermanent` commits the block. It has no independent notification step that can fail and roll the block back. `GP03_SchedulerBlock` adds that step, and its `block_rollback` controls reproduce this trace. Under that failure the earlier tree behaved like the `poison_retry` control: each scan blocked and rolled back while the defect lasted, which breaks `QueuedResolves`, and it sent once the defect cleared. The remedy below closes it, and X2 in [state-machines/README.md](state-machines/README.md#finding-status) is addressed in source.

Remedy, now in source. `_release_sealed_draft` returns the `blocked` outcome and a deferred `_record_blocked` call instead of running it. `process_due_sealed_drafts` commits the block, runs the notice, and commits again. A lost notification loses only the event, never the block.

### TransactionLostError retry boundary

`_record_blocked` sets the savepoint `mailclient_blocked_notice` before it writes the `draft_updated` notice. A failing notice is rolled back to that savepoint and logged, so the block or inbound stale saved before it stays in the transaction. If the rollback to the savepoint also fails, the database has dropped the whole transaction (a deadlock does this), and the saved rows went with it. `_record_blocked` then raises `TransactionLostError`, which is not a `MailClientError`. Each caller decides where the retry starts:

- Scheduler. The block committed before the notice ran. The per-draft `except Exception` rolls back, logs and commits. Only the notice is lost.
- Human release (`release_sealed_draft`). The notice runs in the request transaction, so the error fails the request and the block rolls back with it. The draft stays `queued_undo`, and the client's next release or the scheduler blocks it again.
- Inbound (`invalidate_thread_drafts`, called from `sync_communication_to_thread`). The stale writes and the thread update are lost. `on_communication_after_insert` and `on_communication_on_update` in `framework.py` re-raise `TransactionLostError` instead of logging it, and `backfill_recent_communications` does the same. The Communication insert therefore fails as a whole, so no reply is recorded while a draft behind it stays sendable. The caller that inserts the Communication (Frappe's mail pull, or whoever runs the backfill) MUST retry it. This repository does not guarantee that retry: whether Frappe pulls the failed message again is outside this code and was not checked. Until a retry lands, the reply is missing and the drafts are not stale. `test_draft_lifecycle.py` checks the abort case: the hook raises, nothing is logged, and a retry after rollback stales the drafts.

The models abstract this. `GP03_SealedSend` treats a lost transaction as `TxRollback` or as no step, and `GP03_SchedulerBlock` covers only the scheduler order.

Regression. Add `test_scheduler_block_survives_blocked_notification_failure` to `tests/test_draft_lifecycle.py`, shaped like `test_inbound_hook_failure_in_blocked_notification_leaves_no_draft_sendable`. Seal a draft, revoke the grant, make it due, and make `record_event` raise for a payload with `blocked_reason`. Run the scheduler. Assert the draft is `stale`, all seal fields are `None` and the revision is bumped. Restore the grant and run the scheduler again. Assert it returns `0` and no sent `Communication` exists. Repeat with a queued row that has no `send_after`, which blocks on the same path.

The `DRAFT_TRANSITIONS` table in `mailclient/mail/_core/triage_policy.py` agrees with the model's legal transitions: `human_save`, `agent_save`, `human_patch`, `agent_patch`, `seal`, `cancel`, `inbound`, `release` (`sent` to `sent` is the idempotent retry) and `block` (`queued_undo` to `stale`). `inbound` maps `stale` to itself, and `invalidate_thread_drafts` skips such rows, so it does not bump, as in the model. `agent_propose` on `queued_undo` keeps the state, which the model covers as an agent call that changes nothing.

The model matches the code on human-only seal, the seal hash and inbound checks at release, the sealer-only cancel under `FOR UPDATE`, the revision check before the `already_sent` answer and its `saved + 1` rule on `sent`, the unforced `waiting_undo_window` answer, the scheduler `send_after` filter, the agent-upsert rebase on its own draft, and the single release transaction.

## Limitations

- One draft and one sealing human. Cross-draft effects, such as two drafts on one thread, are not modelled.
- Inbound arrival is atomic and ordered after any open release tx. In the code, inbound sync locks the thread row first (`lock_thread_state`), the same order release uses, so a reply that races an in-flight release waits for it. The model linearises that as send before reply.
- Inbound notification failure is not modelled. `invalidate_thread_drafts` saves every stale draft before it calls `_record_blocked`. A failing notice rolls back to its savepoint and is logged, so the drafts stay stale and the rest of the hook runs. A lost transaction raises `TransactionLostError` through the hook and the whole insert retries, see [TransactionLostError retry boundary](#transactionlosterror-retry-boundary). Either way no draft sends behind the reply, so GP-03 safety holds.
- `GP03_SealClient` has no draft edit and no cold start. `NoStuckRestoredReopen` covers only the client whose own Undo in the current session wrote the restored draft, while the row is unchanged. Another tab, and the same client after a restart that empties memory, may load the seal from SQLite and stop (`VerifyStale`), as `recheckedSeal` intends. `LateRead` models SQLite reads through `fromSqlite`; live thread loads are ordered by `threadLoadSeq` and are not modelled as late reads.
- `doc.save` timestamp checks and the row lock are both abstracted as one serialisation point.
- `sending` is only uncommitted if nothing in the release path commits early. `add_attachments` and the `Email Queue` insert were assumed not to commit.
- Grant and claim changes during an open release tx are allowed. Validation happens once, at the start of the tx, as in the code.
- Policy modes (`propose` versus direct) are nondeterministic per agent call, not a modelled setting.
- One delayed request at a time, captured only from `queued_undo`. A request is never lost, but it may wait forever, so a lost request is a behaviour the model already contains. A delivered request may stay in flight as any kind with the same revision, which covers client retries from `failed` and after `waiting_undo_window`. Two different requests in flight at once are not modelled.
- Seal recovery is one pending client at a time, taken only while no request is in flight. It is modelled as reading the live row. A cached listing is covered because it is a read of an earlier `queued_undo` state, and `lost` is taken at that state.
- `NoForeignAck` and the `saved + 1` rule rest on release being the only bump out of a seal and bumping by exactly one. A second bump inside the release transaction would turn every duplicate into a stale revision, which is safe but not modelled.
- Human release refusals are modelled without the sealer check: the model has one sealing human.
- The guarantee covers versioned callers only. A caller that omits `expected_draft_revision` (older MCP and HTTP clients; the parameter is optional on both) gets the unchecked behaviour of `replay_without_revision` and can still affect a later seal.
- `draft_revision` is abstracted to one "still current" bit per request. This is sound because the revision only grows. It does not model overflow or a revision reset.
- Not modelled: the seal digest fields that omit attachment bytes, signature and headers (X3), and a queued row with a null `send_after`. In the code the scheduler scans such a row and blocks it on the same path as other permanent defects, so it shares the block rollback counterexample.
- Lock order is abstracted as one serialisation point here. `GP03_LockOrder` checks it separately, including the `args["draft_id"]` fallback. See [Lock order](#lock-order-gp03_lockorder).
