---- MODULE GP06_ToDoHandoff_TTrace_1796769791 ----
EXTENDS Sequences, TLCExt, Toolbox, Naturals, TLC, GP06_ToDoHandoff

_expression ==
    LET GP06_ToDoHandoff_TEExpression == INSTANCE GP06_ToDoHandoff_TEExpression
    IN GP06_ToDoHandoff_TEExpression!expression
----

_trace ==
    LET GP06_ToDoHandoff_TETrace == INSTANCE GP06_ToDoHandoff_TETrace
    IN GP06_ToDoHandoff_TETrace!trace
----

_inv ==
    ~(
        TLCGet("level") = Len(_TETrace)
        /\
        handedBackWithGen = (0)
        /\
        leaseGen = (0)
        /\
        assignee = ("outsider")
        /\
        allowedUsers = ({"alice", "bob", "agent"})
        /\
        status = ("open")
    )
----

_init ==
    /\ handedBackWithGen = _TETrace[1].handedBackWithGen
    /\ allowedUsers = _TETrace[1].allowedUsers
    /\ status = _TETrace[1].status
    /\ leaseGen = _TETrace[1].leaseGen
    /\ assignee = _TETrace[1].assignee
----

_next ==
    /\ \E i,j \in DOMAIN _TETrace:
        /\ \/ /\ j = i + 1
              /\ i = TLCGet("level")
        /\ handedBackWithGen  = _TETrace[i].handedBackWithGen
        /\ handedBackWithGen' = _TETrace[j].handedBackWithGen
        /\ allowedUsers  = _TETrace[i].allowedUsers
        /\ allowedUsers' = _TETrace[j].allowedUsers
        /\ status  = _TETrace[i].status
        /\ status' = _TETrace[j].status
        /\ leaseGen  = _TETrace[i].leaseGen
        /\ leaseGen' = _TETrace[j].leaseGen
        /\ assignee  = _TETrace[i].assignee
        /\ assignee' = _TETrace[j].assignee

\* Uncomment the ASSUME below to write the states of the error trace
\* to the given file in Json format. Note that you can pass any tuple
\* to `JsonSerialize`. For example, a sub-sequence of _TETrace.
    \* ASSUME
    \*     LET J == INSTANCE Json
    \*         IN J!JsonSerialize("GP06_ToDoHandoff_TTrace_1796769791.json", _TETrace)

=============================================================================

 Note that you can extract this module `GP06_ToDoHandoff_TEExpression`
  to a dedicated file to reuse `expression` (the module in the 
  dedicated `GP06_ToDoHandoff_TEExpression.tla` file takes precedence 
  over the module `GP06_ToDoHandoff_TEExpression` below).

---- MODULE GP06_ToDoHandoff_TEExpression ----
EXTENDS Sequences, TLCExt, Toolbox, Naturals, TLC, GP06_ToDoHandoff

expression == 
    [
        \* To hide variables of the `GP06_ToDoHandoff` spec from the error trace,
        \* remove the variables below.  The trace will be written in the order
        \* of the fields of this record.
        handedBackWithGen |-> handedBackWithGen
        ,allowedUsers |-> allowedUsers
        ,status |-> status
        ,leaseGen |-> leaseGen
        ,assignee |-> assignee
        
        \* Put additional constant-, state-, and action-level expressions here:
        \* ,_stateNumber |-> _TEPosition
        \* ,_handedBackWithGenUnchanged |-> handedBackWithGen = handedBackWithGen'
        
        \* Format the `handedBackWithGen` variable as Json value.
        \* ,_handedBackWithGenJson |->
        \*     LET J == INSTANCE Json
        \*     IN J!ToJson(handedBackWithGen)
        
        \* Lastly, you may build expressions over arbitrary sets of states by
        \* leveraging the _TETrace operator.  For example, this is how to
        \* count the number of times a spec variable changed up to the current
        \* state in the trace.
        \* ,_handedBackWithGenModCount |->
        \*     LET F[s \in DOMAIN _TETrace] ==
        \*         IF s = 1 THEN 0
        \*         ELSE IF _TETrace[s].handedBackWithGen # _TETrace[s-1].handedBackWithGen
        \*             THEN 1 + F[s-1] ELSE F[s-1]
        \*     IN F[_TEPosition - 1]
    ]

=============================================================================



Parsing and semantic processing can take forever if the trace below is long.
 In this case, it is advised to uncomment the module below to deserialize the
 trace from a generated binary file.

\*
\*---- MODULE GP06_ToDoHandoff_TETrace ----
\*EXTENDS IOUtils, TLC, GP06_ToDoHandoff
\*
\*trace == IODeserialize("GP06_ToDoHandoff_TTrace_1796769791.bin", TRUE)
\*
\*=============================================================================
\*

---- MODULE GP06_ToDoHandoff_TETrace ----
EXTENDS TLC, GP06_ToDoHandoff

trace == 
    <<
    ([handedBackWithGen |-> 0,leaseGen |-> 0,assignee |-> "bob",allowedUsers |-> {"alice", "bob", "agent"},status |-> "open"]),
    ([handedBackWithGen |-> 0,leaseGen |-> 0,assignee |-> "outsider",allowedUsers |-> {"alice", "bob", "agent"},status |-> "open"])
    >>
----


=============================================================================

---- CONFIG GP06_ToDoHandoff_TTrace_1796769791 ----
CONSTANTS
    AllowUnauthorizedAssigneeOrStaleLease = TRUE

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
\* Generated on Tue Dec 08 23:43:11 CET 2026