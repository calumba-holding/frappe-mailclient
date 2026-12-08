---- MODULE GP01_AccountAuth_TTrace_1796769788 ----
EXTENDS Sequences, GP01_AccountAuth_TEConstants, TLCExt, Toolbox, Naturals, TLC, GP01_AccountAuth

_expression ==
    LET GP01_AccountAuth_TEExpression == INSTANCE GP01_AccountAuth_TEExpression
    IN GP01_AccountAuth_TEExpression!expression
----

_trace ==
    LET GP01_AccountAuth_TETrace == INSTANCE GP01_AccountAuth_TETrace
    IN GP01_AccountAuth_TETrace!trace
----

_inv ==
    ~(
        TLCGet("level") = Len(_TETrace)
        /\
        accessed = ({<<u2, a1>>})
        /\
        granted = ({<<u1, a1>>})
    )
----

_init ==
    /\ accessed = _TETrace[1].accessed
    /\ granted = _TETrace[1].granted
----

_next ==
    /\ \E i,j \in DOMAIN _TETrace:
        /\ \/ /\ j = i + 1
              /\ i = TLCGet("level")
        /\ accessed  = _TETrace[i].accessed
        /\ accessed' = _TETrace[j].accessed
        /\ granted  = _TETrace[i].granted
        /\ granted' = _TETrace[j].granted

\* Uncomment the ASSUME below to write the states of the error trace
\* to the given file in Json format. Note that you can pass any tuple
\* to `JsonSerialize`. For example, a sub-sequence of _TETrace.
    \* ASSUME
    \*     LET J == INSTANCE Json
    \*         IN J!JsonSerialize("GP01_AccountAuth_TTrace_1796769788.json", _TETrace)

=============================================================================

 Note that you can extract this module `GP01_AccountAuth_TEExpression`
  to a dedicated file to reuse `expression` (the module in the 
  dedicated `GP01_AccountAuth_TEExpression.tla` file takes precedence 
  over the module `GP01_AccountAuth_TEExpression` below).

---- MODULE GP01_AccountAuth_TEExpression ----
EXTENDS Sequences, GP01_AccountAuth_TEConstants, TLCExt, Toolbox, Naturals, TLC, GP01_AccountAuth

expression == 
    [
        \* To hide variables of the `GP01_AccountAuth` spec from the error trace,
        \* remove the variables below.  The trace will be written in the order
        \* of the fields of this record.
        accessed |-> accessed
        ,granted |-> granted
        
        \* Put additional constant-, state-, and action-level expressions here:
        \* ,_stateNumber |-> _TEPosition
        \* ,_accessedUnchanged |-> accessed = accessed'
        
        \* Format the `accessed` variable as Json value.
        \* ,_accessedJson |->
        \*     LET J == INSTANCE Json
        \*     IN J!ToJson(accessed)
        
        \* Lastly, you may build expressions over arbitrary sets of states by
        \* leveraging the _TETrace operator.  For example, this is how to
        \* count the number of times a spec variable changed up to the current
        \* state in the trace.
        \* ,_accessedModCount |->
        \*     LET F[s \in DOMAIN _TETrace] ==
        \*         IF s = 1 THEN 0
        \*         ELSE IF _TETrace[s].accessed # _TETrace[s-1].accessed
        \*             THEN 1 + F[s-1] ELSE F[s-1]
        \*     IN F[_TEPosition - 1]
    ]

=============================================================================



Parsing and semantic processing can take forever if the trace below is long.
 In this case, it is advised to uncomment the module below to deserialize the
 trace from a generated binary file.

\*
\*---- MODULE GP01_AccountAuth_TETrace ----
\*EXTENDS IOUtils, GP01_AccountAuth_TEConstants, TLC, GP01_AccountAuth
\*
\*trace == IODeserialize("GP01_AccountAuth_TTrace_1796769788.bin", TRUE)
\*
\*=============================================================================
\*

---- MODULE GP01_AccountAuth_TETrace ----
EXTENDS GP01_AccountAuth_TEConstants, TLC, GP01_AccountAuth

trace == 
    <<
    ([accessed |-> {},granted |-> {<<u1, a1>>}]),
    ([accessed |-> {<<u2, a1>>},granted |-> {<<u1, a1>>}])
    >>
----


=============================================================================

---- MODULE GP01_AccountAuth_TEConstants ----
EXTENDS GP01_AccountAuth

CONSTANTS u1, u2, a1, a2

=============================================================================

---- CONFIG GP01_AccountAuth_TTrace_1796769788 ----
CONSTANTS
    Users = { u1 , u2 }
    Accounts = { a1 , a2 }
    GrantUser = u1
    GrantAccount = a1
    AllowUncheckedBypass = TRUE
    a1 = a1
    u1 = u1
    a2 = a2
    u2 = u2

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
\* Generated on Tue Dec 08 23:43:08 CET 2026