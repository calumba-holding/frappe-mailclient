---- MODULE GP05_DocTypeLinking_TTrace_1796770252 ----
EXTENDS Sequences, TLCExt, Toolbox, Naturals, TLC, GP05_DocTypeLinking

_expression ==
    LET GP05_DocTypeLinking_TEExpression == INSTANCE GP05_DocTypeLinking_TEExpression
    IN GP05_DocTypeLinking_TEExpression!expression
----

_trace ==
    LET GP05_DocTypeLinking_TETrace == INSTANCE GP05_DocTypeLinking_TETrace
    IN GP05_DocTypeLinking_TETrace!trace
----

_inv ==
    ~(
        TLCGet("level") = Len(_TETrace)
        /\
        links = ({"note_restricted"})
        /\
        hasWritePerm = ({"note_public"})
    )
----

_init ==
    /\ links = _TETrace[1].links
    /\ hasWritePerm = _TETrace[1].hasWritePerm
----

_next ==
    /\ \E i,j \in DOMAIN _TETrace:
        /\ \/ /\ j = i + 1
              /\ i = TLCGet("level")
        /\ links  = _TETrace[i].links
        /\ links' = _TETrace[j].links
        /\ hasWritePerm  = _TETrace[i].hasWritePerm
        /\ hasWritePerm' = _TETrace[j].hasWritePerm

\* Uncomment the ASSUME below to write the states of the error trace
\* to the given file in Json format. Note that you can pass any tuple
\* to `JsonSerialize`. For example, a sub-sequence of _TETrace.
    \* ASSUME
    \*     LET J == INSTANCE Json
    \*         IN J!JsonSerialize("GP05_DocTypeLinking_TTrace_1796770252.json", _TETrace)

=============================================================================

 Note that you can extract this module `GP05_DocTypeLinking_TEExpression`
  to a dedicated file to reuse `expression` (the module in the 
  dedicated `GP05_DocTypeLinking_TEExpression.tla` file takes precedence 
  over the module `GP05_DocTypeLinking_TEExpression` below).

---- MODULE GP05_DocTypeLinking_TEExpression ----
EXTENDS Sequences, TLCExt, Toolbox, Naturals, TLC, GP05_DocTypeLinking

expression == 
    [
        \* To hide variables of the `GP05_DocTypeLinking` spec from the error trace,
        \* remove the variables below.  The trace will be written in the order
        \* of the fields of this record.
        links |-> links
        ,hasWritePerm |-> hasWritePerm
        
        \* Put additional constant-, state-, and action-level expressions here:
        \* ,_stateNumber |-> _TEPosition
        \* ,_linksUnchanged |-> links = links'
        
        \* Format the `links` variable as Json value.
        \* ,_linksJson |->
        \*     LET J == INSTANCE Json
        \*     IN J!ToJson(links)
        
        \* Lastly, you may build expressions over arbitrary sets of states by
        \* leveraging the _TETrace operator.  For example, this is how to
        \* count the number of times a spec variable changed up to the current
        \* state in the trace.
        \* ,_linksModCount |->
        \*     LET F[s \in DOMAIN _TETrace] ==
        \*         IF s = 1 THEN 0
        \*         ELSE IF _TETrace[s].links # _TETrace[s-1].links
        \*             THEN 1 + F[s-1] ELSE F[s-1]
        \*     IN F[_TEPosition - 1]
    ]

=============================================================================



Parsing and semantic processing can take forever if the trace below is long.
 In this case, it is advised to uncomment the module below to deserialize the
 trace from a generated binary file.

\*
\*---- MODULE GP05_DocTypeLinking_TETrace ----
\*EXTENDS IOUtils, TLC, GP05_DocTypeLinking
\*
\*trace == IODeserialize("GP05_DocTypeLinking_TTrace_1796770252.bin", TRUE)
\*
\*=============================================================================
\*

---- MODULE GP05_DocTypeLinking_TETrace ----
EXTENDS TLC, GP05_DocTypeLinking

trace == 
    <<
    ([links |-> {},hasWritePerm |-> {"note_public"}]),
    ([links |-> {"note_restricted"},hasWritePerm |-> {"note_public"}])
    >>
----


=============================================================================

---- CONFIG GP05_DocTypeLinking_TTrace_1796770252 ----
CONSTANTS
    AllowUnpermittedLink = TRUE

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
\* Generated on Tue Dec 08 23:50:53 CET 2026