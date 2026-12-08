---- MODULE GP06_ToDoHandoff ----
EXTENDS Naturals

CONSTANTS AllowUnauthorizedAssigneeOrStaleLease

VARIABLES allowedUsers, assignee, leaseGen, status, handedBackWithGen

Init ==
  /\ allowedUsers = {"alice", "bob", "agent"}
  /\ assignee = "bob"
  /\ leaseGen = 0
  /\ status = "open"
  /\ handedBackWithGen = 0

Reassign(u) ==
  /\ (AllowUnauthorizedAssigneeOrStaleLease \/ u \in allowedUsers)
  /\ assignee' = u
  /\ UNCHANGED <<allowedUsers, leaseGen, status, handedBackWithGen>>

Claim ==
  /\ leaseGen < 3
  /\ status \in {"open", "claimed"}
  /\ leaseGen' = leaseGen + 1
  /\ status' = "claimed"
  /\ UNCHANGED <<allowedUsers, assignee, handedBackWithGen>>

HandBack(g) ==
  /\ status = "claimed"
  /\ (AllowUnauthorizedAssigneeOrStaleLease \/ g = leaseGen)
  /\ status' = "handed_back"
  /\ handedBackWithGen' = g
  /\ UNCHANGED <<allowedUsers, assignee, leaseGen>>

Next ==
  \/ Reassign("alice")
  \/ Reassign("outsider")
  \/ Claim
  \/ \E g \in 0..3 : HandBack(g)

Spec == Init /\ [][Next]_<<allowedUsers, assignee, leaseGen, status, handedBackWithGen>>

HandoffSafe ==
  /\ assignee \in allowedUsers
  /\ (status = "handed_back" => handedBackWithGen = leaseGen)

====
