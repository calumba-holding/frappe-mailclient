---- MODULE GP02_TriageAndUndo ----
EXTENDS Naturals

CONSTANTS AllowUnconditionalUndo

VARIABLES folder, threadRev, inboundRev, lastOp, undoFolder, undoOp, undoInboundRev

Folders == {"inbox", "archived", "snoozed", "trashed"}

Init ==
  /\ folder = "inbox"
  /\ threadRev = 1
  /\ inboundRev = 1
  /\ lastOp = "init"
  /\ undoFolder = "inbox"
  /\ undoOp = "none"
  /\ undoInboundRev = 1

Archive ==
  /\ folder = "inbox"
  /\ threadRev < 5
  /\ folder' = "archived"
  /\ threadRev' = threadRev + 1
  /\ lastOp' = "archive"
  /\ undoFolder' = folder
  /\ undoOp' = "archive"
  /\ undoInboundRev' = inboundRev
  /\ UNCHANGED inboundRev

Snooze ==
  /\ folder = "inbox"
  /\ threadRev < 5
  /\ folder' = "snoozed"
  /\ threadRev' = threadRev + 1
  /\ lastOp' = "snooze"
  /\ undoFolder' = folder
  /\ undoOp' = "snooze"
  /\ undoInboundRev' = inboundRev
  /\ UNCHANGED inboundRev

InboundArrives ==
  /\ inboundRev < 3
  /\ threadRev < 5
  /\ folder' = IF folder \in {"archived", "snoozed"} THEN "inbox" ELSE folder
  /\ threadRev' = threadRev + 1
  /\ inboundRev' = inboundRev + 1
  /\ lastOp' = "inbound"
  /\ UNCHANGED <<undoFolder, undoOp, undoInboundRev>>

Undo ==
  /\ undoOp /= "none"
  /\ threadRev < 5
  /\ (AllowUnconditionalUndo \/ (lastOp = undoOp /\ inboundRev = undoInboundRev))
  /\ folder' = undoFolder
  /\ threadRev' = threadRev + 1
  /\ lastOp' = "undo"
  /\ undoOp' = "none"
  /\ UNCHANGED <<inboundRev, undoFolder, undoInboundRev>>

Next == Archive \/ Snooze \/ InboundArrives \/ Undo

Spec == Init /\ [][Next]_<<folder, threadRev, inboundRev, lastOp, undoFolder, undoOp, undoInboundRev>>

TypeOK ==
  /\ folder \in Folders
  /\ threadRev >= 1
  /\ inboundRev >= 1

InboundReplyNeverReburiedByUndo ==
  (lastOp = "undo" /\ inboundRev > undoInboundRev) => FALSE

====
