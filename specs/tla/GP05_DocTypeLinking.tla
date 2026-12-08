---- MODULE GP05_DocTypeLinking ----
EXTENDS Naturals

CONSTANTS AllowUnpermittedLink

VARIABLES hasWritePerm, links

Init ==
  /\ hasWritePerm = {"note_public"}
  /\ links = {}

LinkDoc(d) ==
  /\ (AllowUnpermittedLink \/ d \in hasWritePerm)
  /\ links' = links \cup {d}
  /\ UNCHANGED hasWritePerm

UnlinkDoc(d) ==
  /\ d \in links
  /\ links' = links \ {d}
  /\ UNCHANGED hasWritePerm

Next ==
  \/ LinkDoc("note_public")
  \/ LinkDoc("note_restricted")
  \/ UnlinkDoc("note_public")
  \/ UnlinkDoc("note_restricted")

Spec == Init /\ [][Next]_<<hasWritePerm, links>>

LinksAlwaysPermitted == links \subseteq hasWritePerm

====
