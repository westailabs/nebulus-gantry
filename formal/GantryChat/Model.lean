/-
Gantry chat-lifecycle model.

This is a simplified picture of conversation and message handling in
`backend/models/conversation.py`, `backend/models/message.py`,
`backend/services/chat_service.py`, `backend/routers/chat.py`, and
`backend/services/export_service.py`. It is not the Python code.

Simplifications (see also `formal/README.md`):

* Conversations keep a `deleted` flag. The app hard-deletes the row and
  cascade-deletes messages (`cascade="all, delete-orphan"`).
* Deleted conversations and messages stay in the lists as tombstones so
  retired IDs remain visible to the invariant.
* Message owner is stored on the message. The `messages` table has no
  `user_id`; ownership is the parent conversation's `user_id`.
* The ID allocator is a strictly increasing counter that never reuses an
  ID. SQLite `INTEGER PRIMARY KEY` without `AUTOINCREMENT` can reuse a
  rowid after delete. The app defends that case by matching
  `created_at` on later reads and writes; this model keeps `createdAt`
  and also forbids reuse, matching the pilot rule.
* Streaming is split into `startReply` and `finishReply`. The HTTP
  handler saves the user message, streams tokens, then saves the
  assistant message with the `created_at` captured at request start.
* Message bodies, titles, personas, RAG, LTM, audit rows, and auth
  cookies are omitted. A user id on an action stands for an already
  authenticated caller.
* Users are a fixed list in the state. Registration is out of scope.
* Failed actions leave the state unchanged, matching a 404 / no-op.
-/

namespace GantryChat

abbrev UserId := Nat
abbrev ConvId := Nat
abbrev MsgId := Nat
abbrev StreamId := Nat
abbrev Time := Nat

inductive Role where
  | user
  | assistant
  deriving DecidableEq, Repr, BEq

structure Conversation where
  id : ConvId
  owner : UserId
  createdAt : Time
  deleted : Bool
  deriving DecidableEq, Repr, BEq

structure Message where
  id : MsgId
  conversation : ConvId
  owner : UserId
  role : Role
  deleted : Bool
  deriving DecidableEq, Repr, BEq

/-- In-flight assistant reply. `createdAt` is the generation token the
    send path captures before streaming (`conversation.created_at`). -/
structure Stream where
  id : StreamId
  user : UserId
  conversation : ConvId
  createdAt : Time
  deriving DecidableEq, Repr, BEq

structure State where
  users : List UserId
  conversations : List Conversation
  messages : List Message
  streams : List Stream
  nextConvId : Nat
  nextMsgId : Nat
  nextStreamId : Nat
  nextTime : Nat
  deriving DecidableEq, Repr, BEq

inductive Action where
  | createConversation (user : UserId)
  | sendMessage (user : UserId) (conversation : ConvId)
  | startReply (user : UserId) (conversation : ConvId)
  | finishReply (stream : StreamId)
  | deleteConversation (user : UserId) (conversation : ConvId)
  | readConversation (user : UserId) (conversation : ConvId)
  | exportConversation (user : UserId) (conversation : ConvId)
  deriving DecidableEq, Repr, BEq

def init : State :=
  { users := [1, 2]
    conversations := []
    messages := []
    streams := []
    nextConvId := 1
    nextMsgId := 1
    nextStreamId := 1
    nextTime := 1 }

def findUser (s : State) (user : UserId) : Bool :=
  s.users.contains user

def findConv (s : State) (id : ConvId) : Option Conversation :=
  s.conversations.find? (fun c => c.id == id)

def findLiveConv (s : State) (id : ConvId) : Option Conversation :=
  s.conversations.find? (fun c => c.id == id && !c.deleted)

def findStream (s : State) (id : StreamId) : Option Stream :=
  s.streams.find? (fun st => st.id == id)

def ownsLive (s : State) (user : UserId) (id : ConvId) : Bool :=
  match findLiveConv s id with
  | some c => c.owner == user
  | none => false

/-- Live messages of a live conversation, in store order. -/
def liveMessages (s : State) (conv : ConvId) : List Message :=
  s.messages.filter (fun m => m.conversation == conv && !m.deleted)

def addUser (s : State) (user : UserId) : State :=
  if s.users.contains user then s else { s with users := user :: s.users }

def createConversation (s : State) (user : UserId) : State :=
  let s := addUser s user
  let conv : Conversation :=
    { id := s.nextConvId
      owner := user
      createdAt := s.nextTime
      deleted := false }
  { s with
    conversations := conv :: s.conversations
    nextConvId := s.nextConvId + 1
    nextTime := s.nextTime + 1 }

def appendMessage (s : State) (conv : Conversation) (role : Role) : State :=
  let msg : Message :=
    { id := s.nextMsgId
      conversation := conv.id
      owner := conv.owner
      role := role
      deleted := false }
  { s with
    messages := msg :: s.messages
    nextMsgId := s.nextMsgId + 1 }

def sendMessage (s : State) (user : UserId) (convId : ConvId) : State :=
  match findLiveConv s convId with
  | some conv =>
    if conv.owner == user then appendMessage s conv .user else s
  | none => s

def startReply (s : State) (user : UserId) (convId : ConvId) : State :=
  match findLiveConv s convId with
  | some conv =>
    if conv.owner == user then
      let st : Stream :=
        { id := s.nextStreamId
          user := user
          conversation := conv.id
          createdAt := conv.createdAt }
      { s with
        streams := st :: s.streams
        nextStreamId := s.nextStreamId + 1 }
    else s
  | none => s

/-- Save the assistant reply only when the same conversation is still
    live: same id, same owner, same `createdAt`, not deleted. A late
    finish after delete is a no-op, even if a new conversation exists. -/
def finishReply (s : State) (streamId : StreamId) : State :=
  match findStream s streamId with
  | none => s
  | some st =>
    let s' := { s with streams := s.streams.filter (fun x => x.id != streamId) }
    match findLiveConv s st.conversation with
    | some conv =>
      if conv.owner == st.user && conv.createdAt == st.createdAt then
        appendMessage s' conv .assistant
      else s'
    | none => s'

def markConv (k : ConvId) (c : Conversation) : Conversation :=
  if c.id == k then { c with deleted := true } else c

def markMsg (k : ConvId) (m : Message) : Message :=
  if m.conversation == k then { m with deleted := true } else m

def markDeletedMessages (msgs : List Message) (convId : ConvId) : List Message :=
  msgs.map (markMsg convId)

def deleteConversation (s : State) (user : UserId) (convId : ConvId) : State :=
  match findLiveConv s convId with
  | some conv =>
    if conv.owner == user then
      { s with
        conversations := s.conversations.map (markConv convId)
        messages := markDeletedMessages s.messages convId }
    else s
  | none => s

/-- Read and export are observations: they do not change the store. -/
def observe (s : State) (user : UserId) (convId : ConvId) :
    Option (Conversation × List Message) :=
  match findLiveConv s convId with
  | some conv =>
    if conv.owner == user then some (conv, liveMessages s convId) else none
  | none => none

def apply (s : State) : Action → State
  | .createConversation user => createConversation s user
  | .sendMessage user conv => sendMessage s user conv
  | .startReply user conv => startReply s user conv
  | .finishReply stream => finishReply s stream
  | .deleteConversation user conv => deleteConversation s user conv
  | .readConversation _ _ => s
  | .exportConversation _ _ => s

def run (s : State) : List Action → State
  | [] => s
  | a :: rest => run (apply s a) rest

inductive Reachable : State → Prop where
  | init : Reachable init
  | step {s : State} (a : Action) : Reachable s → Reachable (apply s a)

end GantryChat
