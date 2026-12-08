---- MODULE GP02_TriageAndUndo_TTrace_1796769788 ----
EXTENDS Sequences, TLCExt, Toolbox, GP02_TriageAndUndo, Naturals, TLC

_expression ==
    LET GP02_TriageAndUndo_TEExpression == INSTANCE GP02_TriageAndUndo_TEExpression
    IN GP02_TriageAndUndo_TEExpression!expression
----

_trace ==
    LET GP02_TriageAndUndo_TETrace == INSTANCE GP02_TriageAndUndo_TETrace
    IN GP02_TriageAndUndo_TETrace!trace
----

_inv ==
    ~(
        TLCGet("level") = Len(_TETrace)
        /\
        undoOp = ("none")
        /\
        undoFolder = ("inbox")
        /\
        folder = ("inbox")
        /\
        undoInboundRev = (1)
        /\
        threadRev = (4)
        /\
        inboundRev = (2)
        /\
        lastOp = ("undo")
    )
----

_init ==
    /\ folder = _TETrace[1].folder
    /\ inboundRev = _TETrace[1].inboundRev
    /\ lastOp = _TETrace[1].lastOp
    /\ undoOp = _TETrace[1].undoOp
    /\ undoInboundRev = _TETrace[1].undoInboundRev
    /\ threadRev = _TETrace[1].threadRev
    /\ undoFolder = _TETrace[1].undoFolder
----

_next ==
    /\ \E i,j \in DOMAIN _TETrace:
        /\ \/ /\ j = i + 1
              /\ i = TLCGet("level")
        /\ folder  = _TETrace[i].folder
        /\ folder' = _TETrace[j].folder
        /\ inboundRev  = _TETrace[i].inboundRev
        /\ inboundRev' = _TETrace[j].inboundRev
        /\ lastOp  = _TETrace[i].lastOp
        /\ lastOp' = _TETrace[j].lastOp
        /\ undoOp  = _TETrace[i].undoOp
        /\ undoOp' = _TETrace[j].undoOp
        /\ undoInboundRev  = _TETrace[i].undoInboundRev
        /\ undoInboundRev' = _TETrace[j].undoInboundRev
        /\ threadRev  = _TETrace[i].threadRev
        /\ threadRev' = _TETrace[j].threadRev
        /\ undoFolder  = _TETrace[i].undoFolder
        /\ undoFolder' = _TETrace[j].undoFolder

\* Uncomment the ASSUME below to write the states of the error trace
\* to the given file in Json format. Note that you can pass any tuple
\* to `JsonSerialize`. For example, a sub-sequence of _TETrace.
    \* ASSUME
    \*     LET J == INSTANCE Json
    \*         IN J!JsonSerialize("GP02_TriageAndUndo_TTrace_1796769788.json", _TETrace)

=============================================================================

 Note that you can extract this module `GP02_TriageAndUndo_TEExpression`
  to a dedicated file to reuse `expression` (the module in the 
  dedicated `GP02_TriageAndUndo_TEExpression.tla` file takes precedence 
  over the module `GP02_TriageAndUndo_TEExpression` below).

---- MODULE GP02_TriageAndUndo_TEExpression ----
EXTENDS Sequences, TLCExt, Toolbox, GP02_TriageAndUndo, Naturals, TLC

expression == 
    [
        \* To hide variables of the `GP02_TriageAndUndo` spec from the error trace,
        \* remove the variables below.  The trace will be written in the order
        \* of the fields of this record.
        folder |-> folder
        ,inboundRev |-> inboundRev
        ,lastOp |-> lastOp
        ,undoOp |-> undoOp
        ,undoInboundRev |-> undoInboundRev
        ,threadRev |-> threadRev
        ,undoFolder |-> undoFolder
        
        \* Put additional constant-, state-, and action-level expressions here:
        \* ,_stateNumber |-> _TEPosition
        \* ,_folderUnchanged |-> folder = folder'
        
        \* Format the `folder` variable as Json value.
        \* ,_folderJson |->
        \*     LET J == INSTANCE Json
        \*     IN J!ToJson(folder)
        
        \* Lastly, you may build expressions over arbitrary sets of states by
        \* leveraging the _TETrace operator.  For example, this is how to
        \* count the number of times a spec variable changed up to the current
        \* state in the trace.
        \* ,_folderModCount |->
        \*     LET F[s \in DOMAIN _TETrace] ==
        \*         IF s = 1 THEN 0
        \*         ELSE IF _TETrace[s].folder # _TETrace[s-1].folder
        \*             THEN 1 + F[s-1] ELSE F[s-1]
        \*     IN F[_TEPosition - 1]
    ]

=============================================================================



Parsing and semantic processing can take forever if the trace below is long.
 In this case, it is advised to uncomment the module below to deserialize the
 trace from a generated binary file.

\*
\*---- MODULE GP02_TriageAndUndo_TETrace ----
\*EXTENDS IOUtils, GP02_TriageAndUndo, TLC
\*
\*trace == IODeserialize("GP02_TriageAndUndo_TTrace_1796769788.bin", TRUE)
\*
\*=============================================================================
\*

---- MODULE GP02_TriageAndUndo_TETrace ----
EXTENDS GP02_TriageAndUndo, TLC

trace == 
    <<
    ([undoOp |-> "none",undoFolder |-> "inbox",folder |-> "inbox",undoInboundRev |-> 1,threadRev |-> 1,inboundRev |-> 1,lastOp |-> "init"]),
    ([undoOp |-> "archive",undoFolder |-> "inbox",folder |-> "archived",undoInboundRev |-> 1,threadRev |-> 2,inboundRev |-> 1,lastOp |-> "archive"]),
    ([undoOp |-> "archive",undoFolder |-> "inbox",folder |-> "inbox",undoInboundRev |-> 1,threadRev |-> 3,inboundRev |-> 2,lastOp |-> "inbound"]),
    ([undoOp |-> "none",undoFolder |-> "inbox",folder |-> "inbox",undoInboundRev |-> 1,threadRev |-> 4,inboundRev |-> 2,lastOp |-> "undo"])
    >>
----


=============================================================================

---- CONFIG GP02_TriageAndUndo_TTrace_1796769788 ----
CONSTANTS
    AllowUnconditionalUndo = TRUE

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
\* Generated on Tue Dec 08 23:43:09 CET 2026