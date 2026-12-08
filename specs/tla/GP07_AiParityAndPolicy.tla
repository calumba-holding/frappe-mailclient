---- MODULE GP07_AiParityAndPolicy ----
EXTENDS Naturals

CONSTANTS AllowAgentAutoSend

VARIABLES agentPolicySendMode, proposals, outboundSentBy

Init ==
  /\ agentPolicySendMode = IF AllowAgentAutoSend THEN "apply" ELSE "deny"
  /\ proposals = {}
  /\ outboundSentBy = {}

AgentProposeReply ==
  /\ proposals' = proposals \cup {"draft_1"}
  /\ UNCHANGED <<agentPolicySendMode, outboundSentBy>>

AgentAttemptSend ==
  /\ agentPolicySendMode = "apply"
  /\ outboundSentBy' = outboundSentBy \cup {"agent"}
  /\ UNCHANGED <<agentPolicySendMode, proposals>>

HumanSealAndSend ==
  /\ "draft_1" \in proposals
  /\ outboundSentBy' = outboundSentBy \cup {"human"}
  /\ UNCHANGED <<agentPolicySendMode, proposals>>

Next == AgentProposeReply \/ AgentAttemptSend \/ HumanSealAndSend

Spec == Init /\ [][Next]_<<agentPolicySendMode, proposals, outboundSentBy>>

AgentNeverAutoSends == "agent" \notin outboundSentBy

====
