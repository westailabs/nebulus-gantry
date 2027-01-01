import GantryChat.Model

/-
Reuse allocator.

SQLite `INTEGER PRIMARY KEY` without `AUTOINCREMENT` can hand out a
deleted rowid again. This variant hard-deletes conversations and their
messages, keeps free ID lists, and lets create / append reuse a free ID.

Rule 2 of the pilot ("a deleted ID is never handed out again") is false
here. That is a finding, not a weakened theorem. The ordinary create
path always bumps `nextTime`, so reachable timestamps stay distinct.
Under that assumption, a late write is blocked by the `createdAt`
check. If a reused ID also shares the captured timestamp, both late
writes succeed: the timestamp check is not a substitute for never
reusing IDs.
-/

namespace GantryChat.Reuse

abbrev UserId := Nat
abbrev ConvId := Nat
abbrev MsgId := Nat
abbrev StreamId := Nat
abbrev Time := Nat

structure Conversation where
  id : ConvId
  owner : UserId
  createdAt : Time
  deriving DecidableEq, Repr, BEq

structure Message where
  id : MsgId
  conversation : ConvId
  owner : UserId
  createdAt : Time
  deriving DecidableEq, Repr, BEq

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
  freeConvIds : List ConvId
  freeMsgIds : List MsgId
  nextConvId : Nat
  nextMsgId : Nat
  nextStreamId : Nat
  nextTime : Nat
  deriving DecidableEq, Repr, BEq

inductive Action where
  | createConversation (user : UserId) (reuse : Option ConvId)
  | sendMessage (user : UserId) (conversation : ConvId) (createdAt : Time)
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
    freeConvIds := []
    freeMsgIds := []
    nextConvId := 1
    nextMsgId := 1
    nextStreamId := 1
    nextTime := 1 }

def findLiveConv (s : State) (id : ConvId) : Option Conversation :=
  s.conversations.find? (fun c => c.id == id)

def findStream (s : State) (id : StreamId) : Option Stream :=
  s.streams.find? (fun st => st.id == id)

def liveMessages (s : State) (conv : ConvId) (createdAt : Time) : List Message :=
  s.messages.filter (fun m => m.conversation == conv && m.createdAt >= createdAt)

def addUser (s : State) (user : UserId) : State :=
  if s.users.contains user then s else { s with users := user :: s.users }

def allocMsgId (s : State) : MsgId × State :=
  match s.freeMsgIds with
  | id :: rest => (id, { s with freeMsgIds := rest })
  | [] => (s.nextMsgId, { s with nextMsgId := s.nextMsgId + 1 })

def createConversation (s : State) (user : UserId) (reuse : Option ConvId) : State :=
  let s := addUser s user
  match reuse with
  | some id =>
    if s.freeConvIds.contains id && (findLiveConv s id).isNone then
      let conv : Conversation := { id := id, owner := user, createdAt := s.nextTime }
      { s with
        conversations := conv :: s.conversations
        freeConvIds := s.freeConvIds.filter (fun x => x != id)
        nextTime := s.nextTime + 1 }
    else s
  | none =>
    let conv : Conversation :=
      { id := s.nextConvId, owner := user, createdAt := s.nextTime }
    { s with
      conversations := conv :: s.conversations
      nextConvId := s.nextConvId + 1
      nextTime := s.nextTime + 1 }

def appendMessage (s : State) (conv : Conversation) : State :=
  let (id, s) := allocMsgId s
  let msg : Message :=
    { id := id
      conversation := conv.id
      owner := conv.owner
      createdAt := conv.createdAt }
  { s with messages := msg :: s.messages }

/-- Write only when the live conversation still matches id, owner, and createdAt. -/
def sendMessage (s : State) (user : UserId) (convId : ConvId) (createdAt : Time) : State :=
  match findLiveConv s convId with
  | some conv =>
    if conv.owner == user && conv.createdAt == createdAt then appendMessage s conv else s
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

def finishReply (s : State) (streamId : StreamId) : State :=
  match findStream s streamId with
  | none => s
  | some st =>
    let s' := { s with streams := s.streams.filter (fun x => x.id != streamId) }
    match findLiveConv s st.conversation with
    | some conv =>
      if conv.owner == st.user && conv.createdAt == st.createdAt then
        appendMessage s' conv
      else s'
    | none => s'

def deleteConversation (s : State) (user : UserId) (convId : ConvId) : State :=
  match findLiveConv s convId with
  | some conv =>
    if conv.owner == user then
      let gone := s.messages.filter (fun m => m.conversation == convId)
      { s with
        conversations := s.conversations.filter (fun c => c.id != convId)
        messages := s.messages.filter (fun m => m.conversation != convId)
        freeConvIds := convId :: s.freeConvIds
        freeMsgIds := gone.map (·.id) ++ s.freeMsgIds }
    else s
  | none => s

/-- Model export still scopes messages to the live conversation generation.
    The Python export path does not: see issue #39. -/
def observe (s : State) (user : UserId) (convId : ConvId) :
    Option (Conversation × List Message) :=
  match findLiveConv s convId with
  | some conv =>
    if conv.owner == user then some (conv, liveMessages s convId conv.createdAt) else none
  | none => none

def apply (s : State) : Action → State
  | .createConversation user reuse => createConversation s user reuse
  | .sendMessage user conv createdAt => sendMessage s user conv createdAt
  | .startReply user conv => startReply s user conv
  | .finishReply stream => finishReply s stream
  | .deleteConversation user conv => deleteConversation s user conv
  | .readConversation _ _ => s
  | .exportConversation _ _ => s

inductive Reachable : State → Prop where
  | init : Reachable init
  | step {s : State} (a : Action) : Reachable s → Reachable (apply s a)

theorem send_writes_nothing_when_createdAt_differs
    {s : State} {user : UserId} {convId : ConvId} {createdAt : Time}
    {conv : Conversation}
    (hf : findLiveConv s convId = some conv)
    (hne : conv.createdAt ≠ createdAt) :
    sendMessage s user convId createdAt = s := by
  unfold sendMessage
  simp [hf, hne]

theorem send_writes_nothing_when_owner_differs
    {s : State} {user : UserId} {convId : ConvId} {createdAt : Time}
    {conv : Conversation}
    (hf : findLiveConv s convId = some conv)
    (hne : conv.owner ≠ user) :
    sendMessage s user convId createdAt = s := by
  unfold sendMessage
  simp [hf, hne]

theorem finish_writes_nothing_when_createdAt_differs
    {s : State} {st : Stream} {conv : Conversation}
    (hs : findStream s st.id = some st)
    (hf : findLiveConv s st.conversation = some conv)
    (hne : conv.createdAt ≠ st.createdAt) :
    (finishReply s st.id).messages = s.messages := by
  unfold finishReply
  simp [hs, hf, hne]

theorem finish_writes_nothing_when_owner_differs
    {s : State} {st : Stream} {conv : Conversation}
    (hs : findStream s st.id = some st)
    (hf : findLiveConv s st.conversation = some conv)
    (hne : conv.owner ≠ st.user) :
    (finishReply s st.id).messages = s.messages := by
  unfold finishReply
  simp [hs, hf, hne]

theorem observe_owner
    {s : State} {user : UserId} {convId : ConvId}
    {conv : Conversation} {msgs : List Message}
    (h : observe s user convId = some (conv, msgs)) :
    conv.owner = user := by
  unfold observe at h
  cases hf : findLiveConv s convId with
  | none => simp [hf] at h
  | some c =>
    by_cases ho : c.owner = user
    · have hbeq : (c.owner == user) = true := by simp [ho]
      simp [hf, hbeq] at h
      obtain ⟨rfl, _⟩ := h
      exact ho
    · have hbeq : (c.owner == user) = false := by simp [ho]
      simp [hf, hbeq] at h

theorem observe_rejects_other_user
    {s : State} {user : UserId} {convId : ConvId} {conv : Conversation}
    (hf : findLiveConv s convId = some conv) (hne : conv.owner ≠ user) :
    observe s user convId = none := by
  unfold observe
  simp [hf, hne]

/-- Finding: under reuse, rule 2 is false. A deleted conversation ID can
    become live again. Isolation then depends on `createdAt`, not on ID
    retirement. -/
theorem deleted_id_can_be_handed_out_again :
    let s1 := createConversation init 1 none
    let s2 := deleteConversation s1 1 1
    let s3 := createConversation s2 2 (some 1)
    findLiveConv s2 1 = none ∧
      ∃ c, findLiveConv s3 1 = some c ∧ c.id = 1 ∧ c.owner = 2 := by
  decide

/-- After that reuse, a late finish from the first generation writes
    nothing, because the live conversation has a newer `createdAt`. -/
theorem late_finish_after_reuse_writes_nothing :
    let s1 := createConversation init 1 none
    let sStart := startReply s1 1 1
    let s2 := deleteConversation sStart 1 1
    let s3 := createConversation s2 2 (some 1)
    (finishReply s3 1).messages = s3.messages := by
  decide

theorem late_send_after_reuse_writes_nothing :
    let s1 := createConversation init 1 none
    let createdAt :=
      match findLiveConv s1 1 with
      | some c => c.createdAt
      | none => 0
    let s2 := deleteConversation s1 1 1
    let s3 := createConversation s2 2 (some 1)
    sendMessage s3 1 1 createdAt = s3 := by
  decide

/-- Same owner recreates the deleted ID. The owner check would allow the
    write; the newer `createdAt` is what blocks the late finish. -/
theorem late_finish_after_same_owner_reuse_writes_nothing :
    let s1 := createConversation init 1 none
    let captured :=
      match findLiveConv s1 1 with
      | some c => c.createdAt
      | none => 0
    let sStart := startReply s1 1 1
    let s2 := deleteConversation sStart 1 1
    let s3 := createConversation s2 1 (some 1)
    (∃ c, findLiveConv s3 1 = some c ∧ c.owner = 1 ∧ c.createdAt ≠ captured) ∧
      (finishReply s3 1).messages = s3.messages := by
  decide

theorem late_send_after_same_owner_reuse_writes_nothing :
    let s1 := createConversation init 1 none
    let captured :=
      match findLiveConv s1 1 with
      | some c => c.createdAt
      | none => 0
    let s2 := deleteConversation s1 1 1
    let s3 := createConversation s2 1 (some 1)
    (∃ c, findLiveConv s3 1 = some c ∧ c.owner = 1 ∧ c.createdAt ≠ captured) ∧
      sendMessage s3 1 1 captured = s3 := by
  decide

/-- Collision case. The ordinary allocator never produces this state,
    because every create bumps `nextTime`. If a reused ID is given the
    same owner and the same `createdAt`, both late writes succeed. -/
theorem late_writes_succeed_when_reused_id_shares_timestamp :
    let s1 := createConversation init 1 none
    let captured :=
      match findLiveConv s1 1 with
      | some c => c.createdAt
      | none => 0
    let sStart := startReply s1 1 1
    let s2 := deleteConversation sStart 1 1
    let s3 := createConversation { s2 with nextTime := captured } 1 (some 1)
    (∃ c, findLiveConv s3 1 = some c ∧ c.owner = 1 ∧ c.createdAt = captured) ∧
      sendMessage s3 1 1 captured ≠ s3 ∧
      (finishReply s3 1).messages ≠ s3.messages := by
  decide

end GantryChat.Reuse
