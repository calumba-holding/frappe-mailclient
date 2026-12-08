---- MODULE GP07_AiParityAndPolicy_TTrace_1796769796 ----
EXTENDS Sequences, TLCExt, Toolbox, Naturals, TLC, GP07_AiParityAndPolicy

_expression ==
    LET GP07_AiParityAndPolicy_TEExpression == INSTANCE GP07_AiParityAndPolicy_TEExpression
    IN GP07_AiParityAndPolicy_TEExpression!expression
----

_trace ==
    LET GP07_AiParityAndPolicy_TETrace == INSTANCE GP07_AiParityAndPolicy_TETrace
    IN GP07_AiParityAndPolicy_TETrace!trace
----

_inv ==
    ~(
        TLCGet("level") = Len(_TETrace)
        /\
        outboundSentBy = ({"agent"})
        /\
        proposals = ({})
        /\
        agentPolicySendMode = ("apply")
    )
----

_init ==
    /\ agentPolicySendMode = _TETrace[1].agentPolicySendMode
    /\ proposals = _TETrace[1].proposals
    /\ outboundSentBy = _TETrace[1].outboundSentBy
----

_next ==
    /\ \E i,j \in DOMAIN _TETrace:
        /\ \/ /\ j = i + 1
              /\ i = TLCGet("level")
        /\ agentPolicySendMode  = _TETrace[i].agentPolicySendMode
        /\ agentPolicySendMode' = _TETrace[j].agentPolicySendMode
        /\ proposals  = _TETrace[i].proposals
        /\ proposals' = _TETrace[j].proposals
        /\ outboundSentBy  = _TETrace[i].outboundSentBy
        /\ outboundSentBy' = _TETrace[j].outboundSentBy

\* Uncomment the ASSUME below to write the states of the error trace
\* to the given file in Json format. Note that you can pass any tuple
\* to `JsonSerialize`. For example, a sub-sequence of _TETrace.
    \* ASSUME
    \*     LET J == INSTANCE Json
    \*         IN J!JsonSerialize("GP07_AiParityAndPolicy_TTrace_1796769796.json", _TETrace)

=============================================================================

 Note that you can extract this module `GP07_AiParityAndPolicy_TEExpression`
  to a dedicated file to reuse `expression` (the module in the 
  dedicated `GP07_AiParityAndPolicy_TEExpression.tla` file takes precedence 
  over the module `GP07_AiParityAndPolicy_TEExpression` below).

---- MODULE GP07_AiParityAndPolicy_TEExpression ----
EXTENDS Sequences, TLCExt, Toolbox, Naturals, TLC, GP07_AiParityAndPolicy

expression == 
    [
        \* To hide variables of the `GP07_AiParityAndPolicy` spec from the error trace,
        \* remove the variables below.  The trace will be written in the order
        \* of the fields of this record.
        agentPolicySendMode |-> agentPolicySendMode
        ,proposals |-> proposals
        ,outboundSentBy |-> outboundSentBy
        
        \* Put additional constant-, state-, and action-level expressions here:
        \* ,_stateNumber |-> _TEPosition
        \* ,_agentPolicySendModeUnchanged |-> agentPolicySendMode = agentPolicySendMode'
        
        \* Format the `agentPolicySendMode` variable as Json value.
        \* ,_agentPolicySendModeJson |->
        \*     LET J == INSTANCE Json
        \*     IN J!ToJson(agentPolicySendMode)
        
        \* Lastly, you may build expressions over arbitrary sets of states by
        \* leveraging the _TETrace operator.  For example, this is how to
        \* count the number of times a spec variable changed up to the current
        \* state in the trace.
        \* ,_agentPolicySendModeModCount |->
        \*     LET F[s \in DOMAIN _TETrace] ==
        \*         IF s = 1 THEN 0
        \*         ELSE IF _TETrace[s].agentPolicySendMode # _TETrace[s-1].agentPolicySendMode
        \*             THEN 1 + F[s-1] ELSE F[s-1]
        \*     IN F[_TEPosition - 1]
    ]

=============================================================================



Parsing and semantic processing can take forever if the trace below is long.
 In this case, it is advised to uncomment the module below to deserialize the
 trace from a generated binary file.

\*
\*---- MODULE GP07_AiParityAndPolicy_TETrace ----
\*EXTENDS IOUtils, TLC, GP07_AiParityAndPolicy
\*
\*trace == IODeserialize("GP07_AiParityAndPolicy_TTrace_1796769796.bin", TRUE)
\*
\*=============================================================================
\*

---- MODULE GP07_AiParityAndPolicy_TETrace ----
EXTENDS TLC, GP07_AiParityAndPolicy

trace == 
    <<
    ([outboundSentBy |-> {},proposals |-> {},agentPolicySendMode |-> "apply"]),
    ([outboundSentBy |-> {"agent"},proposals |-> {},agentPolicySendMode |-> "apply"])
    >>
----


=============================================================================

---- CONFIG GP07_AiParityAndPolicy_TTrace_1796769796 ----
CONSTANTS
    AllowAgentAutoSend = TRUE

INVARIANT
    _inv

CHECK_DEADLOCK
    \* CHECK_DEADLOCK off because of PROPERTY or INVARIANT above.
    FALSE

INIT
    _init

NEXT
    _next

CONSTANT
    _TETrace <- _trace

ALIAS
    _expression
=============================================================================
\* Generated on Tue Dec 08 23:43:16 CET 2026