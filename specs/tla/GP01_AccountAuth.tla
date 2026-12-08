---- MODULE GP01_AccountAuth ----
EXTENDS Naturals

CONSTANTS Users, Accounts, GrantUser, GrantAccount, AllowUncheckedBypass

VARIABLES granted, accessed

Init ==
  /\ granted = {<<GrantUser, GrantAccount>>}
  /\ accessed = {}

ReadAccount(u, a) ==
  /\ (AllowUncheckedBypass \/ <<u, a>> \in granted)
  /\ accessed' = accessed \cup {<<u, a>>}
  /\ UNCHANGED granted

RevokeGrant(u, a) ==
  /\ <<u, a>> \in granted
  /\ granted' = granted \ {<<u, a>>}
  /\ accessed' = accessed \ {<<u, a>>}

Next ==
  \/ \E u \in Users, a \in Accounts : ReadAccount(u, a)
  \/ \E u \in Users, a \in Accounts : RevokeGrant(u, a)

Spec == Init /\ [][Next]_<<granted, accessed>>

NoUnauthorizedAccess == accessed \subseteq granted

====
