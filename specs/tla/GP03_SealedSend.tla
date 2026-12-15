---- MODULE GP03_SealedSend ----
(***************************************************************************)
(* GP-03: one persisted Mail Draft from creation to the Frappe Email Queue *)
(* handoff (SMTP delivery is out of scope). See docs/gp03-model.md.        *)
(*                                                                         *)
(* st is the committed draft_state. "sending" never commits: it exists     *)
(* only inside a release transaction, modelled by tx > 0 while st stays    *)
(* queued_undo. Payload hashes are abstracted to sealOk (sealed_sha256 =   *)
(* payload_sha256) and inbound revisions to behind (thread inbound_rev #   *)
(* draft base_inbound_rev), so edits and inbound replies are unbounded.    *)
(* draft_revision is abstracted to cmdGap: how many revision bumps (0, 1, *)
(* 2 or more) the one delayed Undo or release command is behind, and to   *)
(* lost: whether a client recovering a seal still sees its exact revision.*)
(***************************************************************************)
EXTENDS Naturals, Sequences

CONSTANTS AllowAgentSeal, Bug

Bugs == {"none", "blind_queued_write", "blind_write_no_recheck", "stale_replay_unseals",
         "agent_patch_unseals", "poison_retry", "no_row_lock", "no_idempotency",
         "no_inbound_guard", "replay_without_revision", "no_seal_cancel_bump",
         "inbound_stales_sent", "auto_ignores_window", "ack_any_revision",
         "recovery_any_revision"}

ASSUME AllowAgentSeal \in BOOLEAN /\ Bug \in Bugs

VARIABLES st, creator, sealed, sealOk, behind, due, claim, grant, review, tx,
          handoffs, replay, unsealedBy, sendOk, lastEvent,
          cmd, cmdGap, cmdSeal, viaCmd, lost, lostSeal

core == <<st, creator, sealed, sealOk, behind, due, claim, grant, review, tx,
          handoffs, replay, unsealedBy, sendOk>>
cmdVars == <<cmd, cmdGap, cmdSeal, viaCmd, lost, lostSeal>>
vars == <<core, lastEvent, cmdVars>>

States == {"absent", "proposed", "editing", "queued_undo", "sent", "stale"}
Editable == {"proposed", "editing", "stale"}
Live == {"proposed", "editing", "queued_undo"}
ExplicitUnseal == {"none", "Cancel", "InboundStale", "ReleaseRejected"}

\* Row lock: SELECT ... FOR UPDATE in release/cancel, and the draft row UPDATE of every writer.
RowFree == tx = 0 \/ Bug = "no_row_lock"

Valid ==
  /\ sealed = "human"
  /\ (sealOk \/ Bug = "blind_write_no_recheck")
  /\ (~behind \/ Bug = "no_inbound_guard")
  /\ grant

Init ==
  /\ st = "absent"
  /\ creator = "none"
  /\ sealed = "none"
  /\ sealOk = TRUE
  /\ behind = FALSE
  /\ due = FALSE
  /\ claim = "none"
  /\ grant = TRUE
  /\ review = FALSE
  /\ tx = 0
  /\ handoffs = 0
  /\ replay = FALSE
  /\ unsealedBy = "none"
  /\ sendOk = TRUE
  /\ lastEvent = "Init"
  /\ cmd = "none"
  /\ cmdGap = 0
  /\ cmdSeal = "same"
  /\ viaCmd = FALSE
  /\ lost = "none"
  /\ lostSeal = "same"

Reject(e) == lastEvent' = e /\ UNCHANGED core

\* HumanWrite callers own replay.
RejectWrite(e) ==
  /\ lastEvent' = e
  /\ UNCHANGED <<st, creator, sealed, sealOk, behind, due, claim, grant, review, tx, handoffs, unsealedBy, sendOk>>

ClearSeal(e) ==
  /\ sealed' = "none"
  /\ sealOk' = TRUE
  /\ due' = FALSE
  /\ unsealedBy' = IF sealed # "none" THEN e ELSE unsealedBy

----
\* Creation (create_or_update_draft without draft_id).

HumanCreate ==
  /\ st = "absent"
  /\ st' = "editing" /\ creator' = "human" /\ behind' = FALSE
  /\ lastEvent' = "HumanCreate"
  /\ UNCHANGED <<sealed, sealOk, due, claim, grant, review, tx, handoffs, replay, unsealedBy, sendOk>>

AgentCreate ==
  /\ st = "absent"
  /\ st' = "proposed" /\ creator' = "agent" /\ behind' = FALSE
  /\ lastEvent' = "AgentCreate"
  /\ UNCHANGED <<sealed, sealOk, due, claim, grant, review, tx, handoffs, replay, unsealedBy, sendOk>>

----
\* Human writes: upsert (rebases onto the thread), block patch (no rebase), offline replay.

HumanWrite(e, rebase) ==
  /\ RowFree
  /\ \/ /\ st \in Editable
        /\ st' = IF rebase THEN "editing" ELSE st
        /\ behind' = IF rebase THEN FALSE ELSE behind
        /\ review' = IF rebase THEN FALSE ELSE review
        /\ ClearSeal(e)
        /\ lastEvent' = e
        /\ UNCHANGED <<creator, claim, grant, tx, handoffs, sendOk>>
     \/ /\ st = "queued_undo"
        /\ Bug \notin {"stale_replay_unseals", "blind_queued_write", "blind_write_no_recheck"}
        /\ RejectWrite(e \o "RejectedQueued")
     \/ /\ st = "queued_undo"
        /\ Bug = "stale_replay_unseals"
        /\ st' = "editing" /\ behind' = (behind /\ ~rebase) /\ review' = FALSE
        /\ ClearSeal(e)
        /\ lastEvent' = e
        /\ UNCHANGED <<creator, claim, grant, tx, handoffs, sendOk>>
     \/ /\ st = "queued_undo"
        /\ Bug \in {"blind_queued_write", "blind_write_no_recheck"}
        /\ sealOk' = FALSE
        /\ lastEvent' = e \o "Blind"
        /\ UNCHANGED <<st, creator, sealed, behind, due, claim, grant, review, tx, handoffs, unsealedBy, sendOk>>
     \/ /\ st \in {"absent", "sent"}
        /\ RejectWrite(e \o "RejectedState")

HumanUpsert == /\ HumanWrite("HumanUpsert", TRUE) /\ UNCHANGED replay
HumanPatch == /\ HumanWrite("HumanPatch", FALSE) /\ UNCHANGED replay

OfflineCapture ==
  /\ ~replay /\ st \in Editable
  /\ replay' = TRUE /\ lastEvent' = "OfflineCapture"
  /\ UNCHANGED <<st, creator, sealed, sealOk, behind, due, claim, grant, review, tx, handoffs, unsealedBy, sendOk>>

OfflineReplay == /\ replay /\ replay' = FALSE /\ HumanWrite("OfflineReplay", TRUE)

----
\* Agent writes. Without own-draft direct-write policy they become proposals (no draft change).

AgentUpsert ==
  /\ RowFree
  /\ \/ /\ st \in Editable /\ creator = "agent"
        /\ st' = "proposed" /\ behind' = FALSE /\ review' = FALSE
        /\ ClearSeal("AgentUpsert")
        /\ lastEvent' = "AgentUpsert"
        /\ UNCHANGED <<creator, claim, grant, tx, handoffs, replay, sendOk>>
     \/ /\ st \in Editable
        /\ Reject("AgentUpsertProposal")
     \/ /\ st \in {"queued_undo", "sent"}
        /\ Reject("AgentUpsertDenied")

AgentPatch ==
  /\ RowFree
  /\ \/ /\ st \in Editable
        /\ Reject("AgentPatch")
     \/ /\ st = "queued_undo" /\ Bug # "agent_patch_unseals"
        /\ Reject("AgentPatchDenied")
     \/ /\ st = "queued_undo" /\ Bug = "agent_patch_unseals"
        /\ st' = "editing"
        /\ ClearSeal("AgentPatch")
        /\ lastEvent' = "AgentPatch"
        /\ UNCHANGED <<creator, behind, claim, grant, review, tx, handoffs, replay, sendOk>>
     \/ /\ st = "sent"
        /\ Reject("AgentPatchDenied")

----
\* Seal (seal_and_queue_draft). Human UI only; undo window 0..60 s, so due may start TRUE.

HumanSeal ==
  /\ RowFree
  /\ \/ /\ st \in {"editing", "proposed"}
        /\ ~behind /\ claim # "other" /\ grant
        /\ st' = "queued_undo" /\ sealed' = "human" /\ sealOk' = TRUE /\ due' \in BOOLEAN
        /\ lastEvent' = "HumanSeal"
        /\ UNCHANGED <<creator, behind, claim, grant, review, tx, handoffs, replay, unsealedBy, sendOk>>
     \/ /\ st \in {"editing", "proposed"}
        /\ (behind \/ claim = "other" \/ ~grant)
        /\ Reject("SealRejected")
     \/ /\ st = "stale"
        /\ Reject("ResealRejectedStale")
     \/ /\ st \in {"queued_undo", "sent"}
        /\ Reject("SealRejectedState")

AgentSeal ==
  /\ RowFree
  /\ st \in {"editing", "proposed"}
  /\ \/ /\ AllowAgentSeal
        /\ st' = "queued_undo" /\ sealed' = "agent" /\ sealOk' = TRUE /\ due' \in BOOLEAN
        /\ lastEvent' = "AgentSeal"
        /\ UNCHANGED <<creator, behind, claim, grant, review, tx, handoffs, replay, unsealedBy, sendOk>>
     \/ /\ ~AllowAgentSeal
        /\ Reject("AgentSealDenied")

----
\* Undo (cancel_queued_send). Only the sealing human, under the row lock.

Cancel ==
  /\ RowFree
  /\ \/ /\ st = "queued_undo"
        /\ st' = "editing" /\ review' = FALSE
        /\ ClearSeal("Cancel")
        /\ lastEvent' = "Cancel"
        /\ UNCHANGED <<creator, behind, claim, grant, tx, handoffs, replay, sendOk>>
     \/ /\ st # "queued_undo"
        /\ Reject("CancelRejectedState")

CancelDenied ==
  /\ st = "queued_undo"
  /\ \/ Reject("CancelDeniedNotSealer")
     \/ Reject("CancelDeniedAgent")

----
\* Environment: undo clock, inbound replies, drafting claims, account grants.

Tick ==
  /\ st = "queued_undo" /\ ~due
  /\ due' = TRUE /\ lastEvent' = "Tick"
  /\ UNCHANGED <<st, creator, sealed, sealOk, behind, claim, grant, review, tx, handoffs, replay, unsealedBy, sendOk>>

\* sync_thread_state: thread inbound_rev bump plus the Mail Draft set_value, serialised after any release tx.
Inbound ==
  /\ ~behind /\ RowFree
  /\ behind' = TRUE
  /\ IF (st \in Live /\ Bug # "no_inbound_guard") \/ (st = "sent" /\ Bug = "inbound_stales_sent")
       THEN /\ st' = "stale" /\ review' = TRUE
            /\ ClearSeal("InboundStale")
            /\ lastEvent' = "InboundStale"
       ELSE /\ lastEvent' = "Inbound"
            /\ UNCHANGED <<st, review, sealed, sealOk, due, unsealedBy>>
  /\ UNCHANGED <<creator, claim, grant, tx, handoffs, replay, sendOk>>

ClaimAcquire ==
  /\ claim = "none" /\ claim' = "other" /\ lastEvent' = "ClaimAcquire"
  /\ UNCHANGED <<st, creator, sealed, sealOk, behind, due, grant, review, tx, handoffs, replay, unsealedBy, sendOk>>

ClaimExpire ==
  /\ claim = "other" /\ claim' = "none" /\ lastEvent' = "ClaimExpire"
  /\ UNCHANGED <<st, creator, sealed, sealOk, behind, due, grant, review, tx, handoffs, replay, unsealedBy, sendOk>>

GrantRevoke ==
  /\ grant /\ grant' = FALSE /\ lastEvent' = "GrantRevoke"
  /\ UNCHANGED <<st, creator, sealed, sealOk, behind, due, claim, review, tx, handoffs, replay, unsealedBy, sendOk>>

GrantRestore ==
  /\ ~grant /\ grant' = TRUE /\ lastEvent' = "GrantRestore"
  /\ UNCHANGED <<st, creator, sealed, sealOk, behind, due, claim, review, tx, handoffs, replay, unsealedBy, sendOk>>

----
\* Release (release_sealed_draft). The scheduler (via=system) releases due drafts and is the
\* only caller that blocks a permanently invalid seal to stale. A human call is Send now
\* (force_immediate) or the undo-bar timer (auto, unforced): its refusals raise and leave the
\* draft queued_undo, and auto waits while the undo window is open.

ReleaseLockFree == tx = 0 \/ Bug = "no_row_lock"
Releasable == st = "queued_undo" \/ (st = "sent" /\ Bug = "no_idempotency")

BeginOk(trigger) ==
  /\ tx < 2
  /\ Releasable /\ Valid /\ claim # "other"
  /\ tx' = tx + 1
  /\ lastEvent' = trigger \o "Begin"
  /\ UNCHANGED <<st, creator, sealed, sealOk, behind, due, claim, grant, review, handoffs, replay, unsealedBy, sendOk>>

SchedBegin == ReleaseLockFree /\ due /\ BeginOk("Sched")

SchedPermanent ==
  /\ ReleaseLockFree /\ due
  /\ st = "queued_undo" /\ ~Valid
  /\ IF Bug = "poison_retry"
       THEN Reject("SchedRejectRolledBack")
       ELSE /\ st' = "stale" /\ review' = TRUE
            /\ ClearSeal("ReleaseRejected")
            /\ lastEvent' = "SchedRejectPermanent"
            /\ UNCHANGED <<creator, behind, claim, grant, tx, handoffs, replay, sendOk>>

SchedTransient ==
  /\ ReleaseLockFree /\ due
  /\ st = "queued_undo" /\ Valid /\ claim = "other"
  /\ Reject("SchedCollision")

ManualRelease(force) ==
  LET t == IF force THEN "Force" ELSE "Auto" IN
  /\ ReleaseLockFree
  /\ \/ /\ st = "sent" /\ Bug # "no_idempotency"
        /\ Reject(t \o "AlreadySent")
     \/ /\ st \in {"absent", "proposed", "editing", "stale"}
        /\ Reject(t \o "NotQueued")
     \/ /\ Releasable /\ ~force /\ ~due /\ Bug # "auto_ignores_window"
        /\ Reject("AutoWaitingUndoWindow")
     \/ /\ Releasable /\ (force \/ due \/ Bug = "auto_ignores_window")
        /\ \/ BeginOk(t)
           \/ /\ ~Valid
              /\ Reject(t \o "Refused")
           \/ /\ Valid /\ claim = "other"
              /\ Reject(t \o "Collision")

ForceRelease == ManualRelease(TRUE)
AutoRelease == ManualRelease(FALSE)

AgentReleaseDenied ==
  /\ st # "absent"
  /\ Reject("AgentReleaseDenied")

\* Communication insert + Email Queue insert + draft_state=sent commit as one transaction.
TxCommit ==
  /\ tx > 0
  /\ tx' = tx - 1
  /\ st' = "sent"
  /\ handoffs' = handoffs + 1
  /\ sendOk' = (sendOk /\ sealed = "human" /\ sealOk /\ ~behind)
  /\ lastEvent' = "TxCommit"
  /\ UNCHANGED <<creator, sealed, sealOk, behind, due, claim, grant, review, replay, unsealedBy>>

\* Transient failure (lock timeout, deadlock, DB error): the whole transaction rolls back.
TxRollback ==
  /\ tx > 0
  /\ tx' = tx - 1
  /\ lastEvent' = "TxRollback"
  /\ UNCHANGED <<st, creator, sealed, sealOk, behind, due, claim, grant, review, handoffs, replay, unsealedBy, sendOk>>

----
\* One delayed human command from the undo bar: Undo (cancel), Send now (force) or the timer
\* (auto). It carries the draft_revision read when it was captured. Cancel, ForceRelease and
\* AutoRelease above are the same commands delivered without delay. A client whose command
\* failed, timed out or got waiting_undo_window may send any command again with the same
\* revision, so delivery may keep a command in flight. cmdGap counts the revision bumps since
\* capture, saturating at 2. cmdSeal is a ghost: "other" once any seal happened after capture.
\* viaCmd is a ghost: the last step delivered a command.

\* Every committed transition bumps draft_revision by one (_apply_transition). The broken
\* variant bumps only on payload writes, as at 589988f.
WriteBumps == {"HumanUpsert", "HumanPatch", "OfflineReplay", "AgentUpsert", "AgentPatch",
               "HumanUpsertBlind", "HumanPatchBlind", "OfflineReplayBlind"}
RevBumps == IF Bug = "no_seal_cancel_bump" THEN WriteBumps
            ELSE WriteBumps \cup {"HumanSeal", "AgentSeal", "Cancel", "InboundStale",
                                  "SchedRejectPermanent", "TxCommit"}
Seals == {"HumanSeal", "AgentSeal"}

CmdKinds == {"cancel", "force", "auto"}

Gap(g) == IF lastEvent' \in RevBumps THEN (IF g >= 1 THEN 2 ELSE g + 1) ELSE g

CmdTrack ==
  /\ UNCHANGED cmd
  /\ cmdGap' = IF cmd # "none" THEN Gap(cmdGap) ELSE cmdGap
  /\ cmdSeal' = IF cmd # "none" /\ lastEvent' \in Seals THEN "other" ELSE cmdSeal
  /\ viaCmd' = FALSE
  /\ lost' = IF lost # "none" /\ lastEvent' \in RevBumps THEN "moved" ELSE lost
  /\ lostSeal' = IF lost # "none" /\ lastEvent' \in Seals THEN "other" ELSE lostSeal

Step(A) == A /\ CmdTrack

CmdCapture ==
  /\ cmd = "none" /\ lost = "none" /\ st = "queued_undo"
  /\ cmd' \in CmdKinds /\ cmdGap' = 0 /\ cmdSeal' = "same" /\ viaCmd' = FALSE
  /\ lastEvent' = "CmdCapture"
  /\ UNCHANGED <<core, lost, lostSeal>>

\* A client that lost the seal answer, or a new client that lists this queued draft (possibly
\* from a cache), holds the seal's draft ID, sealer, hash and saved revision. While the draft is
\* queued_undo, its revision is still the seal's (saved + 1), because every transition out of
\* queued_undo bumps it. lost is "exact" while no bump happened since, else "moved". lostSeal
\* is a ghost: "other" once any seal happened since.
SealLost ==
  /\ lost = "none" /\ cmd = "none" /\ st = "queued_undo"
  /\ lost' = "exact" /\ lostSeal' = "same" /\ viaCmd' = FALSE
  /\ lastEvent' = "SealLost"
  /\ UNCHANGED <<core, cmd, cmdGap, cmdSeal>>

\* recheckedSeal: adopt only a queued_undo row with the same ID, sealer and hash at exactly
\* saved + 1. The adopted revision is the current one; its commands act for the lost seal.
\* Anything else ends the recovery (sealFailed or stale) with no command.
Recover ==
  /\ lost # "none" /\ cmd = "none"
  /\ IF st = "queued_undo" /\ (lost = "exact" \/ Bug = "recovery_any_revision")
       THEN /\ cmd' \in CmdKinds /\ cmdGap' = 0 /\ cmdSeal' = lostSeal
            /\ lastEvent' = "RecoverAdopt"
       ELSE /\ UNCHANGED <<cmd, cmdGap, cmdSeal>>
            /\ lastEvent' = "RecoverStale"
  /\ lost' = "none" /\ lostSeal' = "same" /\ viaCmd' = FALSE
  /\ UNCHANGED core

\* Server order under the row lock: the revision fence runs first. On a sent row it accepts
\* only expected = terminal - 1, the seal revision whose release made the row sent, so only
\* a true duplicate of that seal's release gets already_sent; a cancel at that revision hits
\* the state check. Any other mismatch is a stale revision.
Ackable ==
  /\ st = "sent" /\ Bug # "no_idempotency"
  /\ (cmdGap = 1 \/ (Bug = "ack_any_revision" /\ cmd # "cancel"))

CmdApply ==
  \/ /\ cmdGap = 0 \/ Bug = "replay_without_revision"
     /\ CASE cmd = "cancel" -> Cancel
          [] cmd = "force" -> ForceRelease
          [] cmd = "auto" -> AutoRelease
  \/ /\ cmdGap > 0 /\ Bug # "replay_without_revision" /\ RowFree
     /\ IF Ackable
          THEN Reject(CASE cmd = "cancel" -> "CancelRejectedState"
                        [] cmd = "force" -> "ForceAlreadySent"
                        [] cmd = "auto" -> "AutoAlreadySent")
          ELSE Reject(CASE cmd = "cancel" -> "CancelStaleRevision"
                        [] cmd = "force" -> "ForceStaleRevision"
                        [] cmd = "auto" -> "AutoStaleRevision")

CmdDeliver ==
  /\ cmd # "none"
  /\ CmdApply
  /\ cmd' \in {"none"} \cup CmdKinds
  /\ cmdGap' = IF cmd' = "none" THEN 0 ELSE Gap(cmdGap)
  /\ cmdSeal' = IF cmd' = "none" THEN "same" ELSE cmdSeal
  /\ viaCmd' = TRUE
  /\ UNCHANGED <<lost, lostSeal>>

Next ==
  \/ Step(\/ HumanCreate \/ AgentCreate
          \/ HumanUpsert \/ HumanPatch \/ OfflineCapture \/ OfflineReplay
          \/ AgentUpsert \/ AgentPatch
          \/ HumanSeal \/ AgentSeal
          \/ Cancel \/ CancelDenied
          \/ Tick \/ Inbound \/ ClaimAcquire \/ ClaimExpire \/ GrantRevoke \/ GrantRestore
          \/ SchedBegin \/ SchedPermanent \/ SchedTransient \/ ForceRelease \/ AutoRelease
          \/ AgentReleaseDenied
          \/ TxCommit \/ TxRollback)
  \/ CmdCapture \/ CmdDeliver \/ SealLost \/ Recover

\* Assumptions: the undo clock advances; foreign drafting claims expire; the scheduler keeps
\* running; a release that keeps becoming possible eventually happens; transient DB faults
\* do not recur forever (SF on TxCommit). Humans and agents get no fairness.
Fairness ==
  /\ WF_vars(Step(Tick))
  /\ WF_vars(Step(ClaimExpire))
  /\ SF_vars(Step(SchedBegin))
  /\ SF_vars(Step(SchedPermanent))
  /\ SF_vars(Step(TxCommit))

Spec == Init /\ [][Next]_vars /\ Fairness

\* Negative liveness control: transient faults may recur forever.
SpecNoRecovery ==
  Init /\ [][Next]_vars
  /\ WF_vars(Step(Tick)) /\ WF_vars(Step(ClaimExpire))
  /\ SF_vars(Step(SchedBegin)) /\ SF_vars(Step(SchedPermanent))
  /\ WF_vars(Step(TxCommit \/ TxRollback))

\* Negative liveness control: no fairness on ending a release tx.
SpecNoTxFairness ==
  Init /\ [][Next]_vars
  /\ WF_vars(Step(Tick)) /\ WF_vars(Step(ClaimExpire))
  /\ SF_vars(Step(SchedBegin)) /\ SF_vars(Step(SchedPermanent))

----
TypeOK ==
  /\ st \in States
  /\ creator \in {"none", "human", "agent"}
  /\ sealed \in {"none", "human", "agent"}
  /\ sealOk \in BOOLEAN /\ behind \in BOOLEAN /\ due \in BOOLEAN
  /\ claim \in {"none", "other"} /\ grant \in BOOLEAN /\ review \in BOOLEAN
  /\ tx \in 0..2 /\ handoffs \in Nat /\ replay \in BOOLEAN /\ sendOk \in BOOLEAN
  /\ cmd \in {"none"} \cup CmdKinds /\ cmdGap \in 0..2 /\ cmdSeal \in {"same", "other"}
  /\ viaCmd \in BOOLEAN
  /\ lost \in {"none", "exact", "moved"} /\ lostSeal \in {"same", "other"}
  /\ (lost # "none" => cmd = "none")

\* Every Email Queue handoff came from a valid human seal over the current payload and inbound base.
NoGhostSend ==
  /\ handoffs <= 1
  /\ sendOk
  /\ handoffs = 1 => (st = "sent" /\ sealed = "human")

HumanSealOnly == sealed \in {"none", "human"}

\* queued_undo payload is frozen: the live seal still matches and no reply arrived since.
QueuedImmutable ==
  st = "queued_undo" => (sealed # "none" /\ sealOk /\ ~behind)

\* A live seal disappears only by the sealer's Undo or by a visible stale transition.
NoSilentUnseal ==
  /\ unsealedBy \in ExplicitUnseal
  /\ st = "stale" => (review /\ sealed = "none")
  /\ (sealed # "none") <=> (st \in {"queued_undo", "sent"})

\* "sending" is never committed: an open release tx sits on a committed queued_undo row.
SendingIsTransactional == tx > 0 => (st = "queued_undo" /\ tx = 1)

SentTerminal == [][st = "sent" => st' = "sent"]_vars

\* A delayed Undo, Send now or timer release changes the draft or opens a release only for the seal it was captured from.
NoCrossSealEffect ==
  [][(viaCmd' /\ <<st, sealed, tx>>' # <<st, sealed, tx>>) => cmdSeal = "same"]_vars

\* already_sent tells a client its own seal was handed off, so a delivered command gets it only
\* when no seal happened since its capture (X1: a late release of seal A after seal B was sent).
AlreadySentAnswers == {"ForceAlreadySent", "AutoAlreadySent"}
NoForeignAck == [][(viaCmd' /\ lastEvent' \in AlreadySentAnswers) => cmdSeal = "same"]_vars

\* Only the scheduler on a due draft or an explicit Send now opens a release tx.
UndoWindowHonored == [][tx' > tx => (due \/ lastEvent' = "ForceBegin")]_vars

QueuedResolves == (st = "queued_undo") ~> (st \in {"sent", "stale", "editing"})
TxResolves == (tx > 0) ~> (tx = 0)

\* Witnesses: each must be violated, so the guarded situation is reachable and the property above it is not vacuous.
NeverTxOpen == tx = 0
NeverSent == st # "sent"
NeverStaleCancel == lastEvent # "CancelStaleRevision"
NeverStaleForce == lastEvent # "ForceStaleRevision"
NeverForceRefused == lastEvent # "ForceRefused"
NeverAutoWaits == lastEvent # "AutoWaitingUndoWindow"
NeverDuplicateAck == ~(viaCmd /\ lastEvent \in AlreadySentAnswers)
NeverLateRefusedOnSent ==
  ~(viaCmd /\ st = "sent" /\ cmdSeal = "other" /\ lastEvent \in {"ForceStaleRevision", "AutoStaleRevision"})
NeverRecoverAdopt == lastEvent # "RecoverAdopt"

====
