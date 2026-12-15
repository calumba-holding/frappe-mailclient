---- MODULE GP03_SchedulerBlock ----
\* Factored from GP03_SealedSend: the scheduler's permanent-rejection block and its blocked notification.
\* Seals carry ids, so a send of a once-blocked seal is distinguishable from a send of a later review and reseal.
EXTENDS Naturals

CONSTANTS
  Bug,       \* "none" | "block_rollback": the block and its notification share one transaction
  MaxSeals

VARIABLES st, seal, nextSeal, grant, tx, noticeFor, notice, blocked, sent, lastEvent

vars == <<st, seal, nextSeal, grant, tx, noticeFor, notice, blocked, sent, lastEvent>>

SealIds == 1..MaxSeals

TypeOK ==
  /\ st \in {"editing", "queued", "stale", "sent"}
  /\ seal \in 0..MaxSeals
  /\ nextSeal \in 1..(MaxSeals + 1)
  /\ grant \in BOOLEAN
  /\ tx \in {"none", "block_open", "notify_open"}
  /\ noticeFor \in 0..MaxSeals
  /\ notice \in {"none", "written", "lost"}
  /\ blocked \subseteq SealIds
  /\ sent \in 0..MaxSeals

\* An open combined block transaction holds the draft row lock; a separate notification transaction does not.
RowFree == tx /= "block_open"

Init ==
  /\ st = "queued"
  /\ seal = 1
  /\ nextSeal = 2
  /\ grant \in BOOLEAN
  /\ tx = "none"
  /\ noticeFor = 0
  /\ notice = "none"
  /\ blocked = {}
  /\ sent = 0
  /\ lastEvent = "Init"

GrantRevoke ==
  /\ grant
  /\ grant' = FALSE
  /\ lastEvent' = "GrantRevoke"
  /\ UNCHANGED <<st, seal, nextSeal, tx, noticeFor, notice, blocked, sent>>

GrantRestore ==
  /\ ~grant
  /\ grant' = TRUE
  /\ lastEvent' = "GrantRestore"
  /\ UNCHANGED <<st, seal, nextSeal, tx, noticeFor, notice, blocked, sent>>

\* process_due_sealed_drafts on a due queued draft whose sealer still holds the outgoing grant.
SchedSend ==
  /\ tx = "none"
  /\ st = "queued"
  /\ grant
  /\ st' = "sent"
  /\ sent' = seal
  /\ lastEvent' = "SchedSend"
  /\ UNCHANGED <<seal, nextSeal, grant, tx, noticeFor, notice, blocked>>

\* A revoked grant is a permanent rejection. `blocked` records the decision even if it is later rolled back.
SchedBlock ==
  /\ tx = "none"
  /\ st = "queued"
  /\ ~grant
  /\ blocked' = blocked \cup {seal}
  /\ noticeFor' = seal
  /\ IF Bug = "block_rollback"
       THEN /\ tx' = "block_open"
            /\ UNCHANGED <<st, seal>>
       ELSE /\ st' = "stale"
            /\ seal' = 0
            /\ tx' = "notify_open"
  /\ lastEvent' = "SchedBlock"
  /\ UNCHANGED <<nextSeal, grant, notice, sent>>

NotifyOk ==
  /\ tx \in {"block_open", "notify_open"}
  /\ notice' = "written"
  /\ tx' = "none"
  /\ IF tx = "block_open"
       THEN /\ st' = "stale"
            /\ seal' = 0
       ELSE UNCHANGED <<st, seal>>
  /\ lastEvent' = "NotifyOk"
  /\ UNCHANGED <<nextSeal, grant, noticeFor, blocked, sent>>

\* record_event raises; the scheduler rolls back its open transaction and logs.
NotifyFail ==
  /\ tx \in {"block_open", "notify_open"}
  /\ notice' = "lost"
  /\ tx' = "none"
  /\ lastEvent' = "NotifyFail"
  /\ UNCHANGED <<st, seal, nextSeal, grant, noticeFor, blocked, sent>>

HumanCancel ==
  /\ RowFree
  /\ st = "queued"
  /\ st' = "editing"
  /\ seal' = 0
  /\ lastEvent' = "HumanCancel"
  /\ UNCHANGED <<nextSeal, grant, tx, noticeFor, notice, blocked, sent>>

\* Reopening a stale draft and saving it is the review.
HumanReview ==
  /\ RowFree
  /\ st = "stale"
  /\ st' = "editing"
  /\ lastEvent' = "HumanReview"
  /\ UNCHANGED <<seal, nextSeal, grant, tx, noticeFor, notice, blocked, sent>>

HumanSeal ==
  /\ RowFree
  /\ st = "editing"
  /\ grant
  /\ nextSeal <= MaxSeals
  /\ st' = "queued"
  /\ seal' = nextSeal
  /\ nextSeal' = nextSeal + 1
  /\ lastEvent' = "HumanSeal"
  /\ UNCHANGED <<grant, tx, noticeFor, notice, blocked, sent>>

Next ==
  \/ GrantRevoke \/ GrantRestore
  \/ SchedSend \/ SchedBlock \/ NotifyOk \/ NotifyFail
  \/ HumanCancel \/ HumanReview \/ HumanSeal

\* Notification may fail forever; only an attempt is fair.
Fairness ==
  /\ SF_vars(SchedSend)
  /\ SF_vars(SchedBlock)
  /\ WF_vars(NotifyOk \/ NotifyFail)

Spec == Init /\ [][Next]_vars /\ Fairness

\* A seal the scheduler once found permanently invalid is never handed off, even after the grant returns.
NoBlockedSealSent == sent \notin blocked

\* A notification is attempted only once the block it reports is committed.
DurableBlockBeforeNotify ==
  [][(lastEvent' \in {"NotifyOk", "NotifyFail"}) => ~(st = "queued" /\ seal = noticeFor)]_vars

QueuedResolves == (st = "queued") ~> (st /= "queued")

\* Witnesses: each must be violated under Bug = "none".
NeverRestoredAfterLostNotice == ~(notice = "lost" /\ grant /\ 1 \in blocked /\ tx = "none")
NeverReviewedResealSent == ~(1 \in blocked /\ sent > 1)
====
