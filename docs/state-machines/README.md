# State machines

This folder holds the issue #4 state-machine inventory of Frappe Mailclient. It serves engineers who change lifecycle code and anyone who extends the TLA+ models in `specs/tla/`.

The folder has two kinds of content. Keep them apart when you read it.

- **Baseline inventory.** [server.md](server.md), [frontend.md](frontend.md), [native.md](native.md), the [cross-layer findings](#cross-layer-findings-baseline), the [counterexample traces](#counterexample-traces-baseline) and the [proposed fixes](#proposed-fixes-baseline-proposals) describe committed `main` at `589988f`. They record what was true there. They are not updated when the code changes.
- **Current outcome.** [Current implemented outcome](#current-implemented-outcome) describes the integrated working tree of this worktree on top of `589988f`. It says which findings the code now addresses, with the tests that check them.

| Document | Scope |
| --- | --- |
| [server.md](server.md) | Python application, HTTP and MCP adapters, custom DocTypes, Communication and ToDo hooks, scheduler, IMAP jobs. |
| [frontend.md](frontend.md) | Vue and TypeScript store and components, Socket.IO handlers, WebMCP bridge, Node MCP proxy. |
| [native.md](native.md) | Tauri shell, SQLite cache, outbox, sync engine, session and configuration, agent listener, stdio proxy. |
| [../gp03-model.md](../gp03-model.md) | GP-03 sealed send TLA+ model, its negative and witness configs, and its code divergences. |

## Provenance

The three layer documents describe committed `main` at `589988f2ed1aba670c9df34d02883dff2480b1b5`. They were adopted on 2026-12-15 from the issue #4 server, frontend and native inventories. Line references point to that commit unless a section is marked as an uncommitted delta. The adoption changed the titles, added this provenance, and normalized the evidence labels. Findings and references are otherwise unchanged.

## Evidence labels

- **Static.** The transition or counterexample follows from a trace of source under the stated inputs or event order.
- **Synthetic.** A static finding that a deterministic replay also reproduced with stubs, a Node VM, or in-memory SQLite. It is not a live run.
- **Inferred.** The outcome also depends on scheduling, transaction isolation, Frappe, browser, or provider behavior.
- **Unknown.** The source cannot establish the fact.

A label states how a finding was established. It never claims that a risk occurs in production.

## Current implemented outcome

Scope is the integrated working tree of this worktree: `compose.py`, `triage_policy.py`, `conversations.py`, `proposals.py`, `framework.py`, `errors.py`, the HTTP and MCP send adapters, `frontend/src/policy/composerSend.ts`, `frontend/src/stores/mail.ts`, `ComposerSheet.vue`, and the native `offline_db.rs` and `sync_engine.rs`. It is uncommitted. The #2 full-history delta and the #3 reader delta are not part of it.

### Server draft transitions

`DRAFT_TRANSITIONS` in `mailclient/mail/_core/triage_policy.py` is the only source of legal draft moves. `transition_draft` parses the stored state and looks the pair up. Every committed transition bumps `draft_revision`. The payload hash stays content only.

| Event | Legal moves (from → to) |
| --- | --- |
| `human_save` | `editing`, `proposed`, `stale` → `editing` |
| `agent_save` | `editing`, `proposed`, `stale` → `proposed` |
| `agent_propose` | `editing`, `proposed`, `stale`, `queued_undo` → unchanged (proposal only) |
| `human_patch`, `agent_patch` | `editing`, `proposed`, `stale` → unchanged |
| `seal` | `editing`, `proposed` → `queued_undo` |
| `cancel` | `queued_undo` → `editing` |
| `inbound` | `editing`, `proposed`, `queued_undo` → `stale`. `stale` → `stale`, and `invalidate_thread_drafts` skips it, so no bump |
| `release` | `queued_undo` → `sent`. `sent` → `sent` is the idempotent retry |
| `block` | `queued_undo` → `stale`. Only the scheduler (`via="system"`) applies it, on a permanent seal defect |

**Invalid guard semantics.** A missing pair is a rejection, and nothing is written.

- An unknown stored state raises `ValidationError` for every event.
- `agent_save` or `agent_patch` on `queued_undo` raises `HumanSealRequiredError`.
- `human_save` or `human_patch` on `queued_undo` raises `StaleRevisionError`. Undo Send is the only way back to editing.
- Every other missing pair raises `ValidationError`.
- A cancel or release with `expected_draft_revision` compares it under the row lock. A mismatch raises `StaleRevisionError`. On a `sent` row the request must carry the revision of the seal that sent it, so a retry of that send answers `already_sent` and an older seal's request is refused.
- A malformed `expected_draft_revision` is a `ValidationError` in the facade, and the HTTP and MCP adapters refuse it before the facade.
- A human Send now or timer release on a permanent seal defect raises and leaves `queued_undo`. Only the scheduler turns that defect into `block`.

**Legacy caveat.** `expected_draft_revision` is optional on HTTP and MCP. A caller that omits it keeps the ID-only cancel and release of `589988f`, and can still act on a later seal of the same draft. `get_conversation` drafts carry `supports_send_revision: true` so a client can tell a fencing server from an older one. The composer refuses to arm Undo against a server without it.

### Composer send transitions

`nextComposerSend` in `frontend/src/policy/composerSend.ts` is the client machine. It returns `null` for an event the phase does not accept, and the caller then does nothing. `queued`, `releasing`, `canceling` and `failed` carry the draft revision the server returned for the seal, and every Undo, Send now and timer release sends it.

| Phase | Accepted events → next phase |
| --- | --- |
| `editing` | `seal` → `sealing` |
| `sealing` | `sealed` → `queued`. `sealFailed` → `editing`. `sealUnknown` → `unconfirmed` |
| `unconfirmed` | `check` → `checking`. The store sends `check` only for a thread-backed save |
| `checking` | as `sealing`, plus `stale` → `stopped` |
| `queued` | `sendNow` → `releasing` (forced). `due` → `releasing` (unforced). `undo` → `canceling` |
| `releasing` | `sent` → `editing`. `waiting` → `queued` with the server deadline. `failed` → `failed`. `stale` → `stopped` |
| `canceling` | `canceled` → `editing`. `failed` → `failed`. `stale` → `stopped` |
| `failed` | `sendNow` → `releasing` (forced). `undo` → `canceling`. No timer release |
| `stopped` | terminal for this sheet. The user closes and reopens |

The seal call is fenced as well. `seal_and_send` carries `expected_draft_revision` (the saved revision) and `expected_payload_sha256`, and the server compares the revision under the row lock.

A lost seal answer goes to `unconfirmed`, never back to Seal. `recheckedSeal` reads the live thread and adopts the seal only when the listed draft is that save's own seal, one revision later with the same sealer and hash. A reopened queued draft starts in `checking` at its listed revision. `verifySeal` reads the live thread and adopts only if the live row still has that revision, sealer and hash, then resumes at the server deadline without forcing.

This recovery covers thread-backed drafts only, because the live read is `get_conversation`. A standalone draft or a forward has no thread, so the sheet shows no Check status. A lost seal answer stays `unconfirmed` until the user closes the sheet, and a reopened queued standalone draft opens `stopped`.

**Teammate controls.** `initialComposerSend` takes the signed-in user. A listed queued draft sealed by another user opens `stopped` with the message that only the sealer can undo or send it, so the sheet shows no timer, Undo or Send now. The server refuses the same commands independently: `cancel_queued_send` and `_release_sealed_draft` raise `HumanSealRequiredError` for a non-sealer. **Static**, with `stops a queued draft sealed by someone other than the signed-in user` in `composerSend.test.ts`, `stops a reopened own seal whose live thread shows it sealed by another user` in `mail.test.ts`, and `test_non_sealer_cannot_release_or_block` for the server release. No test cited here covers a non-sealer cancel.

**Undo cache.** After a confirmed Undo, `undoSend` writes the restored draft through `rememberSavedDraft` before the phase returns to `editing`. That merges it into the in-memory detail cache and, on desktop, into SQLite with `mergeSavedDraft`, so a cached copy or a load still in flight no longer lists the old seal. A thread whose composer closed mid-send goes into `composeNeedsLiveLoad`, and its next reply composer opens only from a live load. Offline, a human reply on such a thread is refused with a reconnect toast. On desktop, `OfflineDb::merge_saved_draft` decides the SQLite copy, and memory overrides its verdict only with a strictly higher draft revision. A SQLite reload (`reloadFromSqlite`) skips a thread's snapshot or selected detail when a load or save claimed that thread after the reload started, or when that thread's own SQLite write was still in flight. A thread skipped only for an in-flight write is read from SQLite once more after that write settles, so a newer synced detail still arrives without a later refresh. **Synthetic** for the in-memory path, by `reopens the restored draft for editing after Undo, Close and Reply, despite a refresh from before Undo` in `ComposerSheet.test.ts`. **Synthetic** for the SQLite path in `mail.test.ts`, by `keeps the restored draft when a SQLite reload read the %s before Undo and returns after it` (snapshot, selected detail, pending merge), `writes the restored draft over the sealed one in SQLite and reopens it offline`, and `imports a newer synced detail for an unselected thread whose own write was pending when the reload started`. These tests mock the native store. No test runs the Rust merge against a concurrent reload.

### Finding status

Status against the [baseline findings](#cross-layer-findings-baseline). "Addressed" means the integrated source contains the fix and the named tests target it. No test run is claimed here.

| ID | Status | Evidence |
| --- | --- | --- |
| X1 | Addressed for versioned callers. Seal, cancel and every other transition bump the revision, the server fences seal, cancel and release, and the composer sends the saved revision on seal and the sealed revision afterwards. Legacy callers are not covered, see the caveat above | `tests/test_draft_lifecycle.py`, `tests/test_send_revision_adapters.py`, `frontend/src/policy/composerSend.test.ts`, the `composer send` suite in `frontend/src/stores/mail.test.ts` |
| X2 | Addressed in source. The scheduler blocks a permanent seal defect to `stale`. A queued row without `send_after` is scanned and blocked. A reopened thread-backed queued draft resumes at the server deadline. The block now commits before its notice: `_release_sealed_draft` returns the `draft_updated` notice unsent, and `process_due_sealed_drafts` commits the block, then runs the notice and commits again. The notice runs under a savepoint, so a failing write rolls back only the notice and is logged. The [block rollback counterexample](../gp03-model.md#block-rollback-on-notification-failure) is the historical trace of the earlier working tree, where the block and notice shared one transaction. A human or system call of `release_sealed_draft` commits nothing itself, so its caller's transaction holds the block. Synthetic | `test_scheduler_blocks_permanent_seal_defects_to_stale`, `test_scheduler_scans_and_blocks_a_queued_draft_without_deadline`, `test_scheduler_block_is_committed_before_a_failing_notice_and_never_sends_later`, `test_scheduler_failing_notice_does_not_skip_the_next_due_draft`, `test_user_release_by_system_keeps_its_block_when_the_notice_fails`, `resumes a reopened queued draft at its server deadline without forcing it` |
| X3 | Open. The sealed digest still omits attachment bytes, signature, From and parent headers | none |
| X4 | Addressed for updated clients and servers (2026-12-19). The composer reuses a draft ID across online and queued create attempts and numbers them to protect newer edits. Legacy unkeyed creates remain vulnerable to duplicates. | `composer.tear.ts`, `mail.test.ts`, `e2e/gp03-sealed-send.spec.ts` |
| X5 | Addressed in native source. Each outbox row gets a `ticket` per enqueue, coalesced edit and retry. A replay result settles a row only if it still holds the sent ticket, so a result for an A-B-A edit or a recreated row is dropped as `Superseded` | Rust tests in `clients/desktop/src-tauri/src/offline_db.rs`, including `a_result_for_a_b_a_or_a_recreated_row_is_superseded` and `stale_replay_results_never_touch_a_newer_draft_edit` |
| X6 | Partly addressed. Web list refreshes reject cursor regressions and late responses from superseded requests. The server overlap window and native cursor remain open. | `realtime.tear.ts`, `realtime.test.ts` |
| X7 | Open in this tree. The #2 keyset walk addresses it on its paths, see [Uncommitted deltas](#uncommitted-deltas) | none |
| X8 | Addressed in the client (2026-12-19). Failed flag, triage, undo and account changes preserve independent updates. Each client serializes writes to the shared disabled-account list and retains confirmed settings if a refresh fails. | `flags.tear.ts`, `flags.test.ts`, `triage.tear.ts`, `triage.test.ts`, `accounts.tear.ts`, `accounts.test.ts` |
| X9 | Addressed. Web deltas refresh the selected thread without marking it read and preserve an empty selection. | `realtime.tear.ts`, `realtime.test.ts` |
| X10 | Partly addressed. Outbox dispatch, connectivity and session-expiry writes check the profile epoch after their awaits. The composer drops seal and release answers after a profile reset. Other cache and status writes were not re-traced | `sync_engine.rs` `may_dispatch` and `set_offline_for`. `mail.test.ts` cases on profile reset |
| X11 | Open | none |
| X12 | Open | none |

### Lock order

The intended order is conversation, then draft, then proposal. Release and the scheduler lock the `Mail Thread State` row, then the draft row. Inbound sync locks the thread first (`lock_thread_state`), saves the new `inbound_rev`, then locks and stales the drafts in name order, then supersedes the proposals. Proposal acceptance locks the thread, then the target draft, then the proposal. This removes, in source, the scheduler and inbound cycle that [server.md](server.md) records as an inferred deadlock. **Static.** `test_scheduler_locks_thread_before_draft` and the inbound notice test check the order on a stub store. No MariaDB run checked it.

**Fallback target.** `_target_draft` now resolves a `draft_patch` proposal without a stored `target_draft` to its `args["draft_id"]`, and `decide_proposal` prelocks that draft before the proposal row. After the proposal lock it rereads the target and raises `StaleRevisionError` if the target changed. An earlier working tree locked the fallback draft after the proposal. `GP03_LockOrder` reproduces that order as a deadlock only under its assumption that inbound proposal updates may lock rows of another conversation, see [../gp03-model.md](../gp03-model.md#lock-order-gp03_lockorder). **Static**, by `test_accepting_a_draft_patch_proposal_locks_thread_then_draft_then_proposal` for both target sources. The triage ordering in the same baseline entry was not re-traced.

**Inbound notice failure.** `invalidate_thread_drafts` saves every stale draft and supersedes the proposals before any blocked notice. Each notice runs under a savepoint. A failing notice rolls back to the savepoint and is logged, and the hook goes on to the inbound split move and the `message_inserted` event. **Synthetic**, by the `contained` case of `test_inbound_hook_failing_blocked_notice_still_routes_and_announces_the_message`.

**Transaction lost.** If the rollback to the savepoint also fails, the database dropped the whole transaction, for example on a deadlock. The inbound `inbound_rev` bump and the draft staling are gone with it. `_record_blocked` raises `TransactionLostError`, and it propagates out of `sync_communication_to_thread`, both Communication hooks, and `backfill_recent_communications`, which re-raise it instead of logging it. The caller must retry the whole transaction. Nothing protects the drafts between the failed transaction and the retry: they are `queued_undo` with their original seal and `inbound_rev`, so a scheduler scan in that window can release them. Whether and when Frappe's mail pull or the backfill caller retries is **inferred**. **Synthetic** for the propagation through the hook, by the `aborts_transaction` case of the same test, whose stub store rolls back and replays the hook by hand. **Static** for the backfill path, which has no test.

### Proof limits

- The GP-03 model, its factored models for the scheduler block, seal adoption and lock order, their negative and witness configs in `specs/tla/negative/`, and their limits are in [../gp03-model.md](../gp03-model.md). None of them models the X3 digest gap, or the window between a lost inbound transaction and its retry.
- The server tests run against stub stores, not Frappe or MariaDB. Frappe save conflicts and transaction behavior after caught errors remain inferred.
- The full benchmark, the Rust tests and the native desktop build were not run for this document and are unverified. No E2E run was used.

## Cross-layer findings (baseline)

Ordered by impact on outbound mail first, then data loss, then display correctness. These describe `589988f`. See [Finding status](#finding-status) for the current outcome.

| ID | Finding | Evidence | Where |
| --- | --- | --- | --- |
| X1 | A delayed Undo Send or forced release addresses a later seal of the same draft. The commands carry only the draft ID, and seal does not change `draft_revision`. The UI timer and buttons send that ID-only request, and the offline cache cannot order a sealed copy against an editing copy at the same revision. | Synthetic (server probe, frontend Node VM), static (native cache) | [server.md](server.md#send-retries-races-and-authorization-gaps), [frontend.md](frontend.md#critical-traces-for-the-formal-model) traces 1 and 2, [native.md](native.md#critical-traces) C6 |
| X2 | A queued send can stay queued with no terminal failure. The scheduler retries a permanent guard failure every minute, the Undo Send bar can show zero with Undo still available, and a reopened queued draft starts no countdown. | Synthetic (server), static (frontend, native) | [server.md](server.md#send-retries-races-and-authorization-gaps), [frontend.md](frontend.md#critical-traces-for-the-formal-model) trace 3, [native.md](native.md#composer-and-undo-timer) |
| X3 | The sealed digest covers fewer fields than the sent message. Attachment bytes, signature, From, and parent headers are read at release. | Static | [server.md](server.md#send-retries-races-and-authorization-gaps) |
| X4 | Draft creation has no idempotency key. A lost reply after commit, or an offline create racing an online save, can create a second draft. | Static branch, inferred duplicate | [native.md](native.md#critical-traces) C3, [frontend.md](frontend.md#1-composer-session-draft-persistence-and-queued-send) |
| X5 | Outbox failure writes match by operation ID only. A stale reply can quarantine or back off a newer payload that was never sent. | Synthetic | [native.md](native.md#critical-traces) C2 |
| X6 | Event cursors can skip work. A late commit below the 64-sequence overlap never returns, the native watermark can pass undelivered detail events, and the web store assigns a lower bootstrap sequence over a newer one. | Static, inferred schedule | [server.md](server.md#event-log-deltas-and-adapter-states), [native.md](native.md#critical-traces) C4 and C5, [frontend.md](frontend.md#critical-traces-for-the-formal-model) trace 5 |
| X7 | Offline full sync prunes every authorized thread beyond the first 200 from list, detail, and search. | Synthetic | [native.md](native.md#critical-traces) C1 |
| X8 | Whole-row rollbacks erase later successful updates. This covers optimistic triage, flags, undo, and account enablement. | Static | [frontend.md](frontend.md#critical-traces-for-the-formal-model) trace 4, [frontend.md](frontend.md#2-optimistic-triage-flag-and-undo-machines) |
| X9 | A realtime delta for the selected thread marks it read on the user's behalf. | Static | [frontend.md](frontend.md#critical-traces-for-the-formal-model) trace 5 |
| X10 | Work started under one profile writes status, cache, or expiry after a switch. | Static branch, inferred schedule | [native.md](native.md#critical-traces) C8, [frontend.md](frontend.md#4-session-desktop-events-settings-and-offline-commands) |
| X11 | Personal flag commands overwrite all three bits from a snapshot and push per-user bits to shared IMAP flags. | Static, inferred lost update | [server.md](server.md#personal-flags) |
| X12 | Hand-back by a former holder overrides a reassignment made during the claim. | Static | [server.md](server.md#todo-and-handoff-lease) |

## Counterexample traces (baseline)

| Trace | Layer | Evidence | Summary |
| --- | --- | --- | --- |
| Delayed cancel after reseal | Server | Synthetic | Cancel, reseal by the same human, then a replayed cancel cancels the new seal. |
| Frontend 1 | Frontend | Synthetic | Close between Save and Seal still force-releases after five ticks with the sheet hidden. |
| Frontend 2 | Frontend | Static | Cmd/Ctrl+Enter on a queued draft re-saves and reseals while the old timer can still release. |
| Frontend 3 | Frontend | Static | Cancel or release failure leaves a stale or stranded Undo Send bar. |
| Frontend 4 | Frontend | Static | Archive rollback erases a later successful Star. |
| Frontend 5 | Frontend | Static | Realtime refresh marks unread mail read and can regress `latestSeq`. |
| C1 to C8 | Native | C1, C2, C5 synthetic. Others static branch with inferred schedule. | See [native.md](native.md#critical-traces). |

## Proposed fixes (baseline proposals)

These are the fixes the inventory proposed at `589988f`, kept as written for the open findings and as a record for the addressed ones. [Finding status](#finding-status) says which ones the integrated tree implements, sometimes in a different shape. X5 uses a per-row ticket rather than a params comparison.

| ID | Proposed fix | Test |
| --- | --- | --- |
| X1 | Bump `draft_revision` on seal and cancel. Accept an optional `expected_draft_revision` on `cancel_send` and `release_send`, compared under the existing row lock, with `StaleRevisionError` on mismatch. The UI passes the sealed revision. | Pytest: cancel, reseal, replay cancel with the old revision raises `STALE_REVISION` and leaves `queued_undo`. Vitest: timer release carries the sealed revision. |
| X2 | Scheduler moves a draft out of `queued_undo` after a permanent `MailClientError` guard failure, for example to `stale` with a reason, and keeps retrying only unexpected exceptions. The composer derives its countdown from `send_after`. | Pytest: a seal-mismatch draft leaves `queued_undo` after one scan and is absent from the next. Vitest: reopening a queued draft shows the remaining seconds. |
| X3 | Include attachment content hashes, signature, sender, and parent Message-ID in the sealed digest, or refuse release when they changed. | Pytest: change the account signature after seal, release raises `SEAL_MISMATCH`. |
| X4 | Accept a client operation ID on draft create and store it under a unique key. A repeat returns the existing draft. | Pytest: two creates with one operation ID return one draft name. |
| X5 | Failure and conflict writes compare ID and the raw params that were sent, as success already does. | Rust unit test: stale reject after re-enqueue leaves the new payload pending. |
| X6 | Web store assigns `latestSeq` with `Math.max` and gives bootstrap an invocation generation. Server-side gaps rely on the #2 full-history walk. | Vitest: a late lower bootstrap response leaves `latestSeq` unchanged. |
| X7 | Prune only after a complete walk. The uncommitted #2 keyset walk does this on its paths. | Rust unit test: a 201st thread survives a capped snapshot. |
| X8 | Roll back only the fields the failed action changed, and only while they still hold the optimistic value. | Vitest: Archive fails after Star succeeds, the row stays starred. |
| X9 | Realtime refresh calls `selectThread` with `markRead` false. | Vitest: a delta for an unread selected thread sends no `toggle_flag`. |
| X10 | Check the profile epoch after every await before any status, cache, or event write. | Rust unit test: a flush resumed after an epoch change writes nothing. |
| X11 | Flag commands write one bit with a conditional update. | Pytest: concurrent star and mark-read keep both bits. |
| X12 | Reassignment increments the lease generation. | Pytest: hand-back with the pre-reassignment generation raises `HANDOFF_LEASE_INVALID`. |

## Uncommitted deltas

These sections describe source that is not on `main` and not in this worktree's integrated tree. Runtime behavior was not verified.

- **#2, full-history sync.** Uncommitted in the main checkout at the same base. It adds `sync_history.py`, delta pagination with `has_more`, Communication hook coalescing, native schema v4 with a keyset walk, and frontend paging. See [server.md](server.md#uncommitted-2-delta-main-checkout-not-committed), [native.md](native.md#uncommitted-2-delta), and [frontend.md](frontend.md#uncommitted-2-delta-full-history-sync-and-frontend-paging). Per the inventory, the #2 paths replace the C1 prune and the C5 absent-scope cursor write. C3 and the bounded overlap remain. C2 is addressed by the X5 ticket change above, not by #2.
- **#3, reader worktree.** Worktree `t3-fc35af0a-d2b993d7cedaf924` at the same base. It adds ordered overlays, focus restoration, and mail body segmentation. See [frontend.md](frontend.md#uncommitted-3-delta-reader-worktree).

## Scope limits

- The inventory used no live Frappe, MariaDB, SMTP, IMAP, Socket.IO server, desktop profile, Docker, or E2E run.
- Frappe save conflict semantics, transaction behavior after caught domain errors, Email Queue delivery, and provider responses are inferred or unknown.
- The TLA+ models in `specs/tla/` are bounded. [server.md](server.md#formal-and-test-coverage-at-this-revision) lists what each golden-path model leaves out at the baseline. [../gp03-model.md](../gp03-model.md) covers the current GP-03 model.
- Frappe core, OS internals, and deployment scripts are outside the inventory.
