---------------------- MODULE DeleteWhileStreaming ----------------------
(* Small TLA+ sketch of delete-while-streaming.

   This is optional companion material for the Lean model in formal/.
   It is not model-checked in CI. Lean remains the artifact that proves
   the three isolation rules for every reachable state of the Lean model.

   Comparison:
   - Lean states the store, the actions, and machine-checked proofs.
   - TLA+ states the same race as Next-state actions. A finite instance
     can be explored with TLC, which searches interleavings rather than
     asking for an inductive proof.
   - Neither spec is the Python backend.
*)

EXTENDS Naturals, FiniteSets

CONSTANTS Users, ConvIds

VARIABLES
  live,          \* conversations that still exist, as [id |-> owner]
  deletedIds,    \* conversation IDs that have been deleted
  streaming,     \* in-flight replies: set of [user |-> _, conv |-> _]
  nextConv       \* next fresh conversation ID index

vars == <<live, deletedIds, streaming, nextConv>>

LiveIds == DOMAIN live

Init ==
  /\ live = [i \in {} |-> 0]
  /\ deletedIds = {}
  /\ streaming = {}
  /\ nextConv = 1

Create(u) ==
  /\ u \in Users
  /\ nextConv <= Cardinality(ConvIds)
  /\ LET id == CHOOSE i \in ConvIds : i \notin LiveIds /\ i \notin deletedIds
     IN /\ live' = [live EXCEPT ![id] = u]
        /\ nextConv' = nextConv + 1
  /\ UNCHANGED <<deletedIds, streaming>>

StartReply(u, c) ==
  /\ u \in Users
  /\ c \in LiveIds
  /\ live[c] = u
  /\ streaming' = streaming \cup {[user |-> u, conv |-> c]}
  /\ UNCHANGED <<live, deletedIds, nextConv>>

Delete(u, c) ==
  /\ u \in Users
  /\ c \in LiveIds
  /\ live[c] = u
  /\ live' = [i \in LiveIds \ {c} |-> live[i]]
  /\ deletedIds' = deletedIds \cup {c}
  /\ UNCHANGED <<streaming, nextConv>>

Finish(u, c) ==
  /\ [user |-> u, conv |-> c] \in streaming
  /\ streaming' = streaming \ {[user |-> u, conv |-> c]}
  /\ \/ /\ c \in LiveIds
        /\ live[c] = u
        /\ UNCHANGED <<live, deletedIds, nextConv>>
     \/ /\ c \notin LiveIds
        /\ UNCHANGED <<live, deletedIds, nextConv>>

Next ==
  \/ \E u \in Users : Create(u)
  \/ \E u \in Users, c \in ConvIds : StartReply(u, c)
  \/ \E u \in Users, c \in ConvIds : Delete(u, c)
  \/ \E u \in Users, c \in ConvIds : Finish(u, c)

Spec == Init /\ [][Next]_vars

\* A deleted ID is never live again.
NoReuse == deletedIds \cap LiveIds = {}

\* A finish after delete cannot revive the conversation.
NoLateAttach ==
  \A rec \in streaming :
    rec.conv \in deletedIds => rec.conv \notin LiveIds

=============================================================================
