---- MODULE GP04_MultiplayerPresence ----
EXTENDS Naturals

CONSTANTS AllowCommentLeak

VARIABLES claimHolder, claimEpoch, internalComments, outboundBodies

Init ==
  /\ claimHolder = "none"
  /\ claimEpoch = 0
  /\ internalComments = {}
  /\ outboundBodies = {}

AcquireDraftClaim(u) ==
  /\ claimHolder = "none"
  /\ claimEpoch < 4
  /\ claimHolder' = u
  /\ claimEpoch' = claimEpoch + 1
  /\ UNCHANGED <<internalComments, outboundBodies>>

ReleaseClaim(u) ==
  /\ claimHolder = u
  /\ claimHolder' = "none"
  /\ UNCHANGED <<claimEpoch, internalComments, outboundBodies>>

AddInternalComment ==
  /\ internalComments' = internalComments \cup {"secret_note"}
  /\ UNCHANGED <<claimHolder, claimEpoch, outboundBodies>>

SendOutbound ==
  /\ outboundBodies' =
       IF AllowCommentLeak
       THEN outboundBodies \cup internalComments \cup {"customer_reply"}
       ELSE outboundBodies \cup {"customer_reply"}
  /\ UNCHANGED <<claimHolder, claimEpoch, internalComments>>

Next ==
  \/ AcquireDraftClaim("alice")
  \/ AcquireDraftClaim("bob")
  \/ ReleaseClaim("alice")
  \/ ReleaseClaim("bob")
  \/ AddInternalComment
  \/ SendOutbound

Spec == Init /\ [][Next]_<<claimHolder, claimEpoch, internalComments, outboundBodies>>

InternalCommentsNeverLeak ==
  (internalComments \cap outboundBodies) = {}

====
