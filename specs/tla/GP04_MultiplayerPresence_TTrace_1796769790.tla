---- MODULE GP04_MultiplayerPresence_TTrace_1796769790 ----
EXTENDS Sequences, TLCExt, Toolbox, GP04_MultiplayerPresence, Naturals, TLC

_expression ==
    LET GP04_MultiplayerPresence_TEExpression == INSTANCE GP04_MultiplayerPresence_TEExpression
    IN GP04_MultiplayerPresence_TEExpression!expression
----

_trace ==
    LET GP04_MultiplayerPresence_TETrace == INSTANCE GP04_MultiplayerPresence_TETrace
    IN GP04_MultiplayerPresence_TETrace!trace
----

_inv ==
    ~(
        TLCGet("level") = Len(_TETrace)
        /\
        internalComments = ({"secret_note"})
        /\
        claimHolder = ("none")
        /\
        outboundBodies = ({"secret_note", "customer_reply"})
        /\
        claimEpoch = (0)
    )
----

_init ==
    /\ outboundBodies = _TETrace[1].outboundBodies
    /\ claimEpoch = _TETrace[1].claimEpoch
    /\ internalComments = _TETrace[1].internalComments
    /\ claimHolder = _TETrace[1].claimHolder
----

_next ==
    /\ \E i,j \in DOMAIN _TETrace:
        /\ \/ /\ j = i + 1
              /\ i = TLCGet("level")
        /\ outboundBodies  = _TETrace[i].outboundBodies
        /\ outboundBodies' = _TETrace[j].outboundBodies
        /\ claimEpoch  = _TETrace[i].claimEpoch
        /\ claimEpoch' = _TETrace[j].claimEpoch
        /\ internalComments  = _TETrace[i].internalComments
        /\ internalComments' = _TETrace[j].internalComments
        /\ claimHolder  = _TETrace[i].claimHolder
        /\ claimHolder' = _TETrace[j].claimHolder

\* Uncomment the ASSUME below to write the states of the error trace
\* to the given file in Json format. Note that you can pass any tuple
\* to `JsonSerialize`. For example, a sub-sequence of _TETrace.
    \* ASSUME
    \*     LET J == INSTANCE Json
    \*         IN J!JsonSerialize("GP04_MultiplayerPresence_TTrace_1796769790.json", _TETrace)

=============================================================================

 Note that you can extract this module `GP04_MultiplayerPresence_TEExpression`
  to a dedicated file to reuse `expression` (the module in the 
  dedicated `GP04_MultiplayerPresence_TEExpression.tla` file takes precedence 
  over the module `GP04_MultiplayerPresence_TEExpression` below).

---- MODULE GP04_MultiplayerPresence_TEExpression ----
EXTENDS Sequences, TLCExt, Toolbox, GP04_MultiplayerPresence, Naturals, TLC

expression == 
    [
        \* To hide variables of the `GP04_MultiplayerPresence` spec from the error trace,
        \* remove the variables below.  The trace will be written in the order
        \* of the fields of this record.
        outboundBodies |-> outboundBodies
        ,claimEpoch |-> claimEpoch
        ,internalComments |-> internalComments
        ,claimHolder |-> claimHolder
        
        \* Put additional constant-, state-, and action-level expressions here:
        \* ,_stateNumber |-> _TEPosition
        \* ,_outboundBodiesUnchanged |-> outboundBodies = outboundBodies'
        
        \* Format the `outboundBodies` variable as Json value.
        \* ,_outboundBodiesJson |->
        \*     LET J == INSTANCE Json
        \*     IN J!ToJson(outboundBodies)
        
        \* Lastly, you may build expressions over arbitrary sets of states by
        \* leveraging the _TETrace operator.  For example, this is how to
        \* count the number of times a spec variable changed up to the current
        \* state in the trace.
        \* ,_outboundBodiesModCount |->
        \*     LET F[s \in DOMAIN _TETrace] ==
        \*         IF s = 1 THEN 0
        \*         ELSE IF _TETrace[s].outboundBodies # _TETrace[s-1].outboundBodies
        \*             THEN 1 + F[s-1] ELSE F[s-1]
        \*     IN F[_TEPosition - 1]
    ]

=============================================================================



Parsing and semantic processing can take forever if the trace below is long.
 In this case, it is advised to uncomment the module below to deserialize the
 trace from a generated binary file.

\*
\*---- MODULE GP04_MultiplayerPresence_TETrace ----
\*EXTENDS IOUtils, GP04_MultiplayerPresence, TLC
\*
\*trace == IODeserialize("GP04_MultiplayerPresence_TTrace_1796769790.bin", TRUE)
\*
\*=============================================================================
\*

---- MODULE GP04_MultiplayerPresence_TETrace ----
EXTENDS GP04_MultiplayerPresence, TLC

trace == 
    <<
    ([internalComments |-> {},claimHolder |-> "none",outboundBodies |-> {},claimEpoch |-> 0]),
    ([internalComments |-> {"secret_note"},claimHolder |-> "none",outboundBodies |-> {},claimEpoch |-> 0]),
    ([internalComments |-> {"secret_note"},claimHolder |-> "none",outboundBodies |-> {"secret_note", "customer_reply"},claimEpoch |-> 0])
    >>
----


=============================================================================

---- CONFIG GP04_MultiplayerPresence_TTrace_1796769790 ----
CONSTANTS
    AllowCommentLeak = TRUE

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
\* Generated on Tue Dec 08 23:43:10 CET 2026