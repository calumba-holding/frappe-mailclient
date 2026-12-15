---- MODULE GP03_SealClient ----
\* Factored from GP03_SealedSend: which composer client may hold the undo timer and controls of a queued seal.
\* A client opens a queued draft from a listing that may be any earlier snapshot of the row (a UI or offline cache).
\* A late SQLite read may land after a newer write (LateRead); fromSqlite keeps the newer revision.
EXTENDS Naturals

CONSTANTS
  Bug,     \* "none" | "cache_adopt" | "any_sealer" | "restored_stops" (a late read replaces a newer revision)
  MaxRev

\* a and b are two composers of one user (two tabs, or web and desktop); c is another user.
Clients == {"a", "b", "c"}
User == [x \in Clients |-> IF x = "c" THEN "u2" ELSE "u1"]
NoSeal == [rev |-> 0, sealer |-> "none"]

\* undid[x]: revision of the restored draft x's own successful Undo wrote to its cache, 0 before any.
\* kept[x]: a late read of the undone seal reached x's cache while that restored draft was the row.
VARIABLES row, seen, cache, phase, hold, canceled, undid, kept, lastEvent

vars == <<row, seen, cache, phase, hold, canceled, undid, kept, lastEvent>>

Rows == [st : {"editing", "queued", "sent"}, rev : 1..MaxRev, sealer : {"none", "u1", "u2"}]

TypeOK ==
  /\ row \in Rows
  /\ seen \subseteq Rows
  /\ cache \in [Clients -> seen]
  /\ phase \in [Clients -> {"closed", "editing", "checking", "queued", "stopped"}]
  /\ hold \in [Clients -> [rev : 0..MaxRev, sealer : {"none", "u1", "u2"}]]
  /\ canceled \subseteq 1..MaxRev
  /\ undid \in [Clients -> 0..MaxRev]
  /\ kept \in [Clients -> BOOLEAN]

Init ==
  /\ row = [st |-> "editing", rev |-> 1, sealer |-> "none"]
  /\ seen = {row}
  /\ cache = [x \in Clients |-> row]
  /\ phase = [x \in Clients |-> "closed"]
  /\ hold = [x \in Clients |-> NoSeal]
  /\ canceled = {}
  /\ undid = [x \in Clients |-> 0]
  /\ kept = [x \in Clients |-> FALSE]
  /\ lastEvent = "Init"

Live(s) == row.st = "queued" /\ row.rev = s.rev /\ row.sealer = s.sealer
Named(r) == [rev |-> r.rev, sealer |-> r.sealer]
\* The row is still the restored draft x's own Undo wrote: every write bumps the revision.
OwnRestored(x) == undid[x] = row.rev

\* Any list or thread refresh. The cache never runs ahead of the row.
Refresh(x) ==
  /\ cache[x] /= row
  /\ cache' = [cache EXCEPT ![x] = row]
  /\ lastEvent' = "Refresh"
  /\ UNCHANGED <<row, seen, phase, hold, canceled, undid, kept>>

\* A SQLite read that started before a newer write lands after it. fromSqlite keeps a cached draft
\* whose revision is higher than the read's, so only a newer revision replaces it.
LateRead(x) ==
  /\ \E r \in seen \ {cache[x]} :
       IF r.rev < cache[x].rev /\ Bug /= "restored_stops"
         THEN /\ kept' = [kept EXCEPT ![x] = kept[x] \/ (OwnRestored(x) /\ r.st = "queued" /\ r.rev + 1 = row.rev)]
              /\ lastEvent' = "LateReadKept"
              /\ UNCHANGED cache
         ELSE /\ cache' = [cache EXCEPT ![x] = r]
              /\ lastEvent' = "LateRead"
              /\ UNCHANGED kept
  /\ UNCHANGED <<row, seen, phase, hold, canceled, undid>>

\* initialComposerSend: a listed queued draft only names the seal to check.
Open(x) ==
  /\ phase[x] = "closed"
  /\ IF cache[x].st /= "queued"
       THEN /\ phase' = [phase EXCEPT ![x] = "editing"]
            /\ hold' = [hold EXCEPT ![x] = NoSeal]
            /\ lastEvent' = "OpenEditing"
       ELSE IF Bug /= "any_sealer" /\ cache[x].sealer /= User[x]
         THEN /\ phase' = [phase EXCEPT ![x] = "stopped"]
              /\ hold' = [hold EXCEPT ![x] = NoSeal]
              /\ lastEvent' = "OpenForeignSeal"
         ELSE /\ phase' = [phase EXCEPT ![x] = IF Bug = "cache_adopt" THEN "queued" ELSE "checking"]
              /\ hold' = [hold EXCEPT ![x] = Named(cache[x])]
              /\ lastEvent' = IF Bug = "cache_adopt" THEN "AdoptCached" ELSE "OpenChecking"
  /\ UNCHANGED <<row, seen, cache, canceled, undid, kept>>

\* verifySeal: a live get_conversation read, then recheckedSeal on that row.
\* A listed seal has no saved revision, so any row but the live seal stops it, an undone one too.
Verify(x) ==
  /\ phase[x] = "checking"
  /\ IF Live(hold[x])
       THEN /\ phase' = [phase EXCEPT ![x] = "queued"]
            /\ lastEvent' = "Adopt"
       ELSE /\ phase' = [phase EXCEPT ![x] = "stopped"]
            /\ lastEvent' = "VerifyStale"
  /\ UNCHANGED hold
  /\ UNCHANGED <<row, seen, cache, canceled, undid, kept>>

Seal(x) ==
  /\ phase[x] = "editing"
  /\ row.st = "editing"
  /\ row.rev < MaxRev
  /\ row' = [st |-> "queued", rev |-> row.rev + 1, sealer |-> User[x]]
  /\ seen' = seen \cup {row'}
  /\ phase' = [phase EXCEPT ![x] = "queued"]
  /\ hold' = [hold EXCEPT ![x] = [rev |-> row.rev + 1, sealer |-> User[x]]]
  /\ lastEvent' = "Seal"
  /\ UNCHANGED <<cache, canceled, undid, kept>>

\* cancel_send with expected_draft_revision; the server refuses a non-sealer or a moved revision.
\* rememberSavedDraft puts the restored row in this client's cache.
Undo(x) ==
  /\ phase[x] = "queued"
  /\ row.rev < MaxRev
  /\ IF Live(hold[x]) /\ hold[x].sealer = User[x]
       THEN /\ row' = [st |-> "editing", rev |-> row.rev + 1, sealer |-> "none"]
            /\ seen' = seen \cup {row'}
            /\ cache' = [cache EXCEPT ![x] = row']
            /\ canceled' = canceled \cup {hold[x].rev}
            /\ phase' = [phase EXCEPT ![x] = "editing"]
            /\ hold' = [hold EXCEPT ![x] = NoSeal]
            /\ undid' = [undid EXCEPT ![x] = row'.rev]
            /\ kept' = [kept EXCEPT ![x] = FALSE]
            /\ lastEvent' = "Undo"
       ELSE /\ phase' = [phase EXCEPT ![x] = "stopped"]
            /\ lastEvent' = "UndoRefused"
            /\ UNCHANGED <<row, seen, cache, canceled, hold, undid, kept>>

\* The undo-bar timer or Send now; release_send with expected_draft_revision.
Release(x) ==
  /\ phase[x] = "queued"
  /\ row.rev < MaxRev
  /\ IF Live(hold[x]) /\ hold[x].sealer = User[x]
       THEN /\ row' = [row EXCEPT !.st = "sent", !.rev = row.rev + 1]
            /\ seen' = seen \cup {row'}
            /\ phase' = [phase EXCEPT ![x] = "closed"]
            /\ lastEvent' = "Release"
       ELSE /\ phase' = [phase EXCEPT ![x] = "stopped"]
            /\ lastEvent' = "ReleaseRefused"
            /\ UNCHANGED <<row, seen>>
  /\ hold' = [hold EXCEPT ![x] = NoSeal]
  /\ UNCHANGED <<cache, canceled, undid, kept>>

\* composerCanClose: a queued composer cannot close until Undo or Send settles.
Close(x) ==
  /\ phase[x] \in {"editing", "stopped"}
  /\ phase' = [phase EXCEPT ![x] = "closed"]
  /\ hold' = [hold EXCEPT ![x] = NoSeal]
  /\ lastEvent' = "Close"
  /\ UNCHANGED <<row, seen, cache, canceled, undid, kept>>

Next == \E x \in Clients :
  Refresh(x) \/ LateRead(x) \/ Open(x) \/ Verify(x) \/ Seal(x) \/ Undo(x) \/ Release(x) \/ Close(x)

Spec == Init /\ [][Next]_vars

Adopts(x) == phase[x] /= "queued" /\ phase'[x] = "queued" /\ lastEvent' /= "Seal"

\* A client takes the timer and controls only of the seal that is live in the row at that step.
AdoptOnlyLive == [][\A x \in Clients : Adopts(x) => Live(hold'[x])]_vars

\* A canceled seal never comes back as a queued composer.
NoCanceledRevival == [][\A x \in Clients : Adopts(x) => hold'[x].rev \notin canceled]_vars

\* A client that undid a seal in this session reopens its unchanged restored draft for editing:
\* the reopen never lands queued or stopped. Another tab's stale listing may still stop (VerifyStale).
NoStuckRestoredReopen ==
  [][\A x \in Clients :
       (phase[x] \in {"closed", "checking"} /\ phase'[x] \in {"queued", "stopped"}) => ~OwnRestored(x)]_vars

\* Only the sealer's own client holds the undo timer, Undo and Send now.
OnlySealerControls == \A x \in Clients : phase[x] = "queued" => hold[x].sealer = User[x]

\* Witnesses: each must be violated under Bug = "none".
NeverAdopt == lastEvent /= "Adopt"
NeverCanceledCacheStopped == ~(lastEvent = "VerifyStale" /\ \E x \in Clients : hold[x].rev \in canceled)
NeverForeignSealOpened == lastEvent /= "OpenForeignSeal"
\* Action witness: the undoing client itself reopens for editing after a late read of the seal was kept out.
NeverRestoredReopen ==
  [][\A x \in Clients : ~(phase[x] = "closed" /\ phase'[x] = "editing" /\ OwnRestored(x) /\ kept[x])]_vars

\* One composer client acts; the others only keep their caches. Used by the late-read controls.
OneComposer == \A x \in Clients \ {"a"} : phase[x] = "closed"
====
