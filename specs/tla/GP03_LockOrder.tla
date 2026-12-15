---- MODULE GP03_LockOrder ----
\* Factored from GP03_SealedSend: row-lock order of inbound invalidation, proposal acceptance and release.
\* Each transaction takes its locks in sequence and releases them all at commit.
\* The proposal is on conversation T1. The draft is on T1 (sameThread) or on T2.
EXTENDS Naturals, Sequences

CONSTANTS Bug   \* "none" | "fallback_late_lock": decide_proposal prelocks only a stored target_draft

Procs == {"inbound", "accept", "release"}
Resources == {"T1", "T2", "D", "P"}

VARIABLES target, sameThread, scope, held, pc, lastEvent

vars == <<target, sameThread, scope, held, pc, lastEvent>>

DraftThread == IF sameThread THEN "T1" ELSE "T2"

\* "row": the inbound proposal update locks only its own thread's proposals.
\* "range": it may also wait on a neighbouring proposal row (InnoDB next-key locks on the thread_id index).
InboundProposals == IF sameThread \/ scope = "range" THEN <<"P">> ELSE <<>>

LockSeq(p) ==
  CASE p = "inbound" -> <<DraftThread, "D">> \o InboundProposals
    [] p = "release" -> <<DraftThread, "D">>
    [] p = "accept" ->
         IF Bug = "fallback_late_lock" /\ target = "args"
           THEN <<"T1", "P", "D">>
           ELSE <<"T1", "D", "P">>

Waiting(p) == pc[p] <= Len(LockSeq(p))
Committing(p) == pc[p] = Len(LockSeq(p)) + 1
Done(p) == pc[p] = Len(LockSeq(p)) + 2
NextLock(p) == LockSeq(p)[pc[p]]

TypeOK ==
  /\ target \in {"explicit", "args"}
  /\ sameThread \in BOOLEAN
  /\ scope \in {"row", "range"}
  /\ held \in [Resources -> Procs \cup {"none"}]
  /\ pc \in [Procs -> 1..5]

Init ==
  /\ target \in {"explicit", "args"}
  /\ sameThread \in BOOLEAN
  /\ scope \in {"row", "range"}
  /\ held = [r \in Resources |-> "none"]
  /\ pc = [p \in Procs |-> 1]
  /\ lastEvent = "Init"

Acquire(p) ==
  /\ Waiting(p)
  /\ held[NextLock(p)] = "none"
  /\ held' = [held EXCEPT ![NextLock(p)] = p]
  /\ pc' = [pc EXCEPT ![p] = pc[p] + 1]
  /\ lastEvent' = <<p, NextLock(p)>>
  /\ UNCHANGED <<target, sameThread, scope>>

Commit(p) ==
  /\ Committing(p)
  /\ held' = [r \in Resources |-> IF held[r] = p THEN "none" ELSE held[r]]
  /\ pc' = [pc EXCEPT ![p] = pc[p] + 1]
  /\ lastEvent' = <<p, "commit">>
  /\ UNCHANGED <<target, sameThread, scope>>

CanStep(p) == Committing(p) \/ (Waiting(p) /\ held[NextLock(p)] = "none")

Next == \E p \in Procs : Acquire(p) \/ Commit(p)

Spec == Init /\ [][Next]_vars /\ \A p \in Procs : WF_vars(Acquire(p) \/ Commit(p))

\* No wait-for cycle: unless every transaction committed, one of them can step.
NoDeadlock == (\A p \in Procs : Done(p)) \/ (\E p \in Procs : CanStep(p))

AllCommit == <>(\A p \in Procs : Done(p))

\* Witness: must be violated under Bug = "none". Args-fallback acceptance on another thread's draft waits
\* for inbound to release that draft, the interleaving the fallback_late_lock control deadlocks on.
NeverArgsAcceptWaitsOnInbound ==
  ~(target = "args" /\ ~sameThread /\ Waiting("accept") /\ NextLock("accept") = "D" /\ held["D"] = "inbound")
====
