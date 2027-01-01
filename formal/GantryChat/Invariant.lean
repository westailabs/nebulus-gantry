import GantryChat.Model

namespace GantryChat

/- Structural invariant. Isolation, no-reuse, and delete-safety are
   consequences of this invariant plus the action definitions. -/

def convIds (s : State) : List ConvId :=
  s.conversations.map (·.id)

def msgIds (s : State) : List MsgId :=
  s.messages.map (·.id)

def streamIds (s : State) : List StreamId :=
  s.streams.map (·.id)

def convTimes (s : State) : List Time :=
  s.conversations.map (·.createdAt)

def UniqueIds (xs : List Nat) : Prop :=
  xs.Pairwise (· ≠ ·)

def AllLt (xs : List Nat) (n : Nat) : Prop :=
  ∀ x, x ∈ xs → x < n

def ConvWellFormed (s : State) (c : Conversation) : Prop :=
  c.owner ∈ s.users ∧ c.id < s.nextConvId ∧ c.createdAt < s.nextTime

def MsgWellFormed (s : State) (m : Message) : Prop :=
  m.id < s.nextMsgId ∧
    ∃ c, c ∈ s.conversations ∧ c.id = m.conversation ∧ c.owner = m.owner ∧
      (m.deleted = true ∨ c.deleted = false) ∧
      (c.deleted = true → m.deleted = true)

def StreamWellFormed (s : State) (st : Stream) : Prop :=
  st.id < s.nextStreamId ∧
    ∃ c, c ∈ s.conversations ∧ c.id = st.conversation ∧
      c.owner = st.user ∧ c.createdAt = st.createdAt

structure Inv (s : State) : Prop where
  convIdsUnique : UniqueIds (convIds s)
  msgIdsUnique : UniqueIds (msgIds s)
  streamIdsUnique : UniqueIds (streamIds s)
  convTimesUnique : UniqueIds (convTimes s)
  convIdsLt : AllLt (convIds s) s.nextConvId
  msgIdsLt : AllLt (msgIds s) s.nextMsgId
  streamIdsLt : AllLt (streamIds s) s.nextStreamId
  convTimesLt : AllLt (convTimes s) s.nextTime
  convOk : ∀ c, c ∈ s.conversations → ConvWellFormed s c
  msgOk : ∀ m, m ∈ s.messages → MsgWellFormed s m
  streamOk : ∀ st, st ∈ s.streams → StreamWellFormed s st

end GantryChat
