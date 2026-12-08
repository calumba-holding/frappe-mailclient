---- MODULE GP03_SealedSend ----
EXTENDS Naturals

CONSTANTS AllowAgentSeal

VARIABLES draftState, draftHash, sealedHash, sealedBy, inboundRev, baseInboundRev, sentCount

Init ==
  /\ draftState = "proposed"
  /\ draftHash = 1
  /\ sealedHash = 0
  /\ sealedBy = "none"
  /\ inboundRev = 1
  /\ baseInboundRev = 1
  /\ sentCount = 0

EditDraft ==
  /\ draftState \in {"proposed", "editing", "queued_undo"}
  /\ draftHash < 3
  /\ draftState' = "editing"
  /\ draftHash' = draftHash + 1
  /\ sealedHash' = 0
  /\ sealedBy' = "none"
  /\ UNCHANGED <<inboundRev, baseInboundRev, sentCount>>

HumanSeal ==
  /\ draftState \in {"proposed", "editing"}
  /\ inboundRev = baseInboundRev
  /\ draftState' = "queued_undo"
  /\ sealedHash' = draftHash
  /\ sealedBy' = "human"
  /\ UNCHANGED <<draftHash, inboundRev, baseInboundRev, sentCount>>

AgentSeal ==
  /\ AllowAgentSeal
  /\ draftState \in {"proposed", "editing"}
  /\ draftState' = "queued_undo"
  /\ sealedHash' = draftHash
  /\ sealedBy' = "agent"
  /\ UNCHANGED <<draftHash, inboundRev, baseInboundRev, sentCount>>

CancelUndo ==
  /\ draftState = "queued_undo"
  /\ draftState' = "editing"
  /\ sealedHash' = 0
  /\ sealedBy' = "none"
  /\ UNCHANGED <<draftHash, inboundRev, baseInboundRev, sentCount>>

InboundArrives ==
  /\ inboundRev < 2
  /\ inboundRev' = inboundRev + 1
  /\ draftState' = IF draftState \in {"proposed", "editing", "queued_undo"} THEN "stale" ELSE draftState
  /\ UNCHANGED <<draftHash, sealedHash, sealedBy, baseInboundRev, sentCount>>

ReleaseSend ==
  /\ draftState = "queued_undo"
  /\ sealedHash = draftHash
  /\ inboundRev = baseInboundRev
  /\ draftState' = "sent"
  /\ sentCount' = sentCount + 1
  /\ UNCHANGED <<draftHash, sealedHash, sealedBy, inboundRev, baseInboundRev>>

Next == EditDraft \/ HumanSeal \/ AgentSeal \/ CancelUndo \/ InboundArrives \/ ReleaseSend

Spec == Init /\ [][Next]_<<draftState, draftHash, sealedHash, sealedBy, inboundRev, baseInboundRev, sentCount>>

NoGhostSend ==
  sentCount > 0 => (sealedBy = "human" /\ sealedHash = draftHash /\ sentCount = 1)

====
