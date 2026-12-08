---- MODULE GP03_SealedSend_TTrace_1796770251 ----
EXTENDS Sequences, TLCExt, GP03_SealedSend, Toolbox, Naturals, TLC

_expression ==
    LET GP03_SealedSend_TEExpression == INSTANCE GP03_SealedSend_TEExpression
    IN GP03_SealedSend_TEExpression!expression
----

_trace ==
    LET GP03_SealedSend_TETrace == INSTANCE GP03_SealedSend_TETrace
    IN GP03_SealedSend_TETrace!trace
----

_inv ==
    ~(
        TLCGet("level") = Len(_TETrace)
        /\
        sealedBy = ("agent")
        /\
        draftState = ("sent")
        /\
        baseInboundRev = (1)
        /\
        sealedHash = (1)
        /\
        inboundRev = (1)
        /\
        sentCount = (1)
        /\
        draftHash = (1)
    )
----

_init ==
    /\ baseInboundRev = _TETrace[1].baseInboundRev
    /\ sealedHash = _TETrace[1].sealedHash
    /\ sentCount = _TETrace[1].sentCount
    /\ inboundRev = _TETrace[1].inboundRev
    /\ sealedBy = _TETrace[1].sealedBy
    /\ draftHash = _TETrace[1].draftHash
    /\ draftState = _TETrace[1].draftState
----

_next ==
    /\ \E i,j \in DOMAIN _TETrace:
        /\ \/ /\ j = i + 1
              /\ i = TLCGet("level")
        /\ baseInboundRev  = _TETrace[i].baseInboundRev
        /\ baseInboundRev' = _TETrace[j].baseInboundRev
        /\ sealedHash  = _TETrace[i].sealedHash
        /\ sealedHash' = _TETrace[j].sealedHash
        /\ sentCount  = _TETrace[i].sentCount
        /\ sentCount' = _TETrace[j].sentCount
        /\ inboundRev  = _TETrace[i].inboundRev
        /\ inboundRev' = _TETrace[j].inboundRev
        /\ sealedBy  = _TETrace[i].sealedBy
        /\ sealedBy' = _TETrace[j].sealedBy
        /\ draftHash  = _TETrace[i].draftHash
        /\ draftHash' = _TETrace[j].draftHash
        /\ draftState  = _TETrace[i].draftState
        /\ draftState' = _TETrace[j].draftState

\* Uncomment the ASSUME below to write the states of the error trace
\* to the given file in Json format. Note that you can pass any tuple
\* to `JsonSerialize`. For example, a sub-sequence of _TETrace.
    \* ASSUME
    \*     LET J == INSTANCE Json
    \*         IN J!JsonSerialize("GP03_SealedSend_TTrace_1796770251.json", _TETrace)

=============================================================================

 Note that you can extract this module `GP03_SealedSend_TEExpression`
  to a dedicated file to reuse `expression` (the module in the 
  dedicated `GP03_SealedSend_TEExpression.tla` file takes precedence 
  over the module `GP03_SealedSend_TEExpression` below).

---- MODULE GP03_SealedSend_TEExpression ----
EXTENDS Sequences, TLCExt, GP03_SealedSend, Toolbox, Naturals, TLC

expression == 
    [
        \* To hide variables of the `GP03_SealedSend` spec from the error trace,
        \* remove the variables below.  The trace will be written in the order
        \* of the fields of this record.
        baseInboundRev |-> baseInboundRev
        ,sealedHash |-> sealedHash
        ,sentCount |-> sentCount
        ,inboundRev |-> inboundRev
        ,sealedBy |-> sealedBy
        ,draftHash |-> draftHash
        ,draftState |-> draftState
        
        \* Put additional constant-, state-, and action-level expressions here:
        \* ,_stateNumber |-> _TEPosition
        \* ,_baseInboundRevUnchanged |-> baseInboundRev = baseInboundRev'
        
        \* Format the `baseInboundRev` variable as Json value.
        \* ,_baseInboundRevJson |->
        \*     LET J == INSTANCE Json
        \*     IN J!ToJson(baseInboundRev)
        
        \* Lastly, you may build expressions over arbitrary sets of states by
        \* leveraging the _TETrace operator.  For example, this is how to
        \* count the number of times a spec variable changed up to the current
        \* state in the trace.
        \* ,_baseInboundRevModCount |->
        \*     LET F[s \in DOMAIN _TETrace] ==
        \*         IF s = 1 THEN 0
        \*         ELSE IF _TETrace[s].baseInboundRev # _TETrace[s-1].baseInboundRev
        \*             THEN 1 + F[s-1] ELSE F[s-1]
        \*     IN F[_TEPosition - 1]
    ]

=============================================================================



Parsing and semantic processing can take forever if the trace below is long.
 In this case, it is advised to uncomment the module below to deserialize the
 trace from a generated binary file.

\*
\*---- MODULE GP03_SealedSend_TETrace ----
\*EXTENDS IOUtils, GP03_SealedSend, TLC
\*
\*trace == IODeserialize("GP03_SealedSend_TTrace_1796770251.bin", TRUE)
\*
\*=============================================================================
\*

---- MODULE GP03_SealedSend_TETrace ----
EXTENDS GP03_SealedSend, TLC

trace == 
    <<
    ([sealedBy |-> "none",draftState |-> "proposed",baseInboundRev |-> 1,sealedHash |-> 0,inboundRev |-> 1,sentCount |-> 0,draftHash |-> 1]),
    ([sealedBy |-> "agent",draftState |-> "queued_undo",baseInboundRev |-> 1,sealedHash |-> 1,inboundRev |-> 1,sentCount |-> 0,draftHash |-> 1]),
    ([sealedBy |-> "agent",draftState |-> "sent",baseInboundRev |-> 1,sealedHash |-> 1,inboundRev |-> 1,sentCount |-> 1,draftHash |-> 1])
    >>
----


=============================================================================

---- CONFIG GP03_SealedSend_TTrace_1796770251 ----
CONSTANTS
    AllowAgentSeal = TRUE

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
\* Generated on Tue Dec 08 23:50:51 CET 2026