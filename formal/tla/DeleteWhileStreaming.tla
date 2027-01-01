---------------------- MODULE DeleteWhileStreaming ----------------------
(* Unchecked TLA+ sketch of delete-while-streaming.

   This file is optional companion material for the Lean model in formal/.
   It is not model-checked in CI, and TLC has not been run on it here.
   Lean remains the artifact that proves the isolation rules.

   Finish attempts to write a message. The write happens only when the
   conversation is still live and still owned by the streaming user.
   NoLateAttach says every stored message belongs to a live conversation.

   Comparison:
   - Lean states the store, the actions, and machine-checked proofs.
   - This sketch states the same race as Next-state actions. A finite
     instance could be explored with TLC. That search has not been done.
   - Neither spec is the Python backend.
*)

EXTENDS Naturals, FiniteSets

CONSTANTS Users, ConvIds

VARIABLES
  live,          \* conversations that still exist, as [id |-> owner]
  deletedIds,    \* conversation IDs that have been deleted
  streaming,     \* in-flight replies: set of [user |-> _, conv |-> _]
  messages,      \* saved replies: set of [conv |-> _, owner |-> _]
  nextConv       \* next fresh conversation ID index

vars == <<live, deletedIds, streaming, messages, nextConv>>

LiveIds == DOMAIN live

Init ==
  /\ live = [i \in {} |-> 0]
  /\ deletedIds = {}
  /\ streaming = {}
  /\ messages = {}
  /\ nextConv = 1

Create(u) ==
  /\ u \in Users
  /\ nextConv <= Cardinality(ConvIds)
  /\ LET id == CHOOSE i \in ConvIds : i \notin LiveIds /\ i \notin deletedIds
     IN /\ live' = [live EXCEPT ![id] = u]
        /\ nextConv' = nextConv + 1
  /\ UNCHANGED <<deletedIds, streaming, messages>>

StartReply(u, c) ==
  /\ u \in Users
  /\ c \in LiveIds
  /\ live[c] = u
  /\ streaming' = streaming \cup {[user |-> u, conv |-> c]}
  /\ UNCHANGED <<live, deletedIds, messages, nextConv>>

Delete(u, c) ==
  /\ u \in Users
  /\ c \in LiveIds
  /\ live[c] = u
  /\ live' = [i \in LiveIds \ {c} |-> live[i]]
  /\ deletedIds' = deletedIds \cup {c}
  /\ messages' = {m \in messages : m.conv /= c}
  /\ UNCHANGED <<streaming, nextConv>>

Finish(u, c) ==
  /\ [user |-> u, conv |-> c] \in streaming
  /\ streaming' = streaming \ {[user |-> u, conv |-> c]}
  /\ \/ /\ c \in LiveIds
        /\ live[c] = u
        /\ messages' = messages \cup {[conv |-> c, owner |-> u]}
        /\ UNCHANGED <<live, deletedIds, nextConv>>
     \/ /\ \/ c \notin LiveIds
           \/ live[c] /= u
        /\ UNCHANGED <<live, deletedIds, messages, nextConv>>

Next ==
  \/ \E u \in Users : Create(u)
  \/ \E u \in Users, c \in ConvIds : StartReply(u, c)
  \/ \E u \in Users, c \in ConvIds : Delete(u, c)
  \/ \E u \in Users, c \in ConvIds : Finish(u, c)

Spec == Init /\ [][Next]_vars

\* A deleted ID is never live again.
NoReuse == deletedIds \cap LiveIds = {}

\* A saved reply belongs to a conversation that is still live.
NoLateAttach ==
  \A m \in messages : m.conv \in LiveIds

=============================================================================
