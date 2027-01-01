import GantryChat.Invariant

namespace GantryChat

theorem mem_of_contains {α : Type} [BEq α] [LawfulBEq α] {a : α} {xs : List α}
    (h : xs.contains a = true) : a ∈ xs :=
  (List.contains_iff_mem).1 h

theorem contains_of_mem {α : Type} [BEq α] [LawfulBEq α] {a : α} {xs : List α}
    (h : a ∈ xs) : xs.contains a = true :=
  (List.contains_iff_mem).2 h

theorem allLt_not_mem {xs : List Nat} {n : Nat} (h : AllLt xs n) : n ∉ xs := by
  intro hm
  exact Nat.lt_irrefl n (h n hm)

theorem unique_cons {x : Nat} {xs : List Nat}
    (hn : x ∉ xs) (hu : UniqueIds xs) : UniqueIds (x :: xs) := by
  refine List.Pairwise.cons ?_ hu
  intro y hy eq
  exact hn (eq ▸ hy)

theorem allLt_cons {x : Nat} {xs : List Nat} {n : Nat}
    (hx : x < n) (h : AllLt xs n) : AllLt (x :: xs) n := by
  intro y hy
  cases hy with
  | head => exact hx
  | tail _ hy' => exact h y hy'

theorem allLt_mono {xs : List Nat} {n m : Nat}
    (h : AllLt xs n) (hle : n ≤ m) : AllLt xs m := by
  intro x hx
  exact Nat.lt_of_lt_of_le (h x hx) hle

theorem markConv_id (k : ConvId) (c : Conversation) : (markConv k c).id = c.id := by
  unfold markConv; split <;> rfl

theorem markConv_owner (k : ConvId) (c : Conversation) : (markConv k c).owner = c.owner := by
  unfold markConv; split <;> rfl

theorem markConv_createdAt (k : ConvId) (c : Conversation) :
    (markConv k c).createdAt = c.createdAt := by
  unfold markConv; split <;> rfl

theorem markConv_deleted_of_eq (k : ConvId) (c : Conversation) (h : c.id = k) :
    (markConv k c).deleted = true := by
  unfold markConv
  have : (c.id == k) = true := beq_iff_eq.mpr h
  simp [this]

theorem markConv_eq_of_ne (k : ConvId) (c : Conversation) (h : c.id ≠ k) :
    markConv k c = c := by
  unfold markConv
  have : (c.id == k) = false := beq_eq_false_iff_ne.mpr h
  simp [this]

theorem markMsg_id (k : ConvId) (m : Message) : (markMsg k m).id = m.id := by
  unfold markMsg; split <;> rfl

theorem markMsg_conversation (k : ConvId) (m : Message) :
    (markMsg k m).conversation = m.conversation := by
  unfold markMsg; split <;> rfl

theorem markMsg_owner (k : ConvId) (m : Message) : (markMsg k m).owner = m.owner := by
  unfold markMsg; split <;> rfl

theorem markMsg_role (k : ConvId) (m : Message) : (markMsg k m).role = m.role := by
  unfold markMsg; split <;> rfl

theorem markMsg_deleted_of_eq (k : ConvId) (m : Message) (h : m.conversation = k) :
    (markMsg k m).deleted = true := by
  unfold markMsg
  have : (m.conversation == k) = true := beq_iff_eq.mpr h
  simp [this]

theorem markMsg_eq_of_ne (k : ConvId) (m : Message) (h : m.conversation ≠ k) :
    markMsg k m = m := by
  unfold markMsg
  have : (m.conversation == k) = false := beq_eq_false_iff_ne.mpr h
  simp [this]

theorem map_mark_conv_ids (cs : List Conversation) (k : ConvId) :
    (cs.map (markConv k)).map (·.id) = cs.map (·.id) := by
  induction cs with
  | nil => rfl
  | cons c rest ih =>
    change (markConv k c).id :: ((rest.map (markConv k)).map (·.id))
      = c.id :: rest.map (·.id)
    rw [ih, markConv_id]

theorem pairwise_map_id_conv {cs : List Conversation} (k : ConvId)
    (h : UniqueIds (cs.map (·.id))) :
    UniqueIds ((cs.map (markConv k)).map (·.id)) := by
  rw [map_mark_conv_ids]
  exact h

theorem map_mark_msg_ids (ms : List Message) (k : ConvId) :
    (markDeletedMessages ms k).map (·.id) = ms.map (·.id) := by
  induction ms with
  | nil => rfl
  | cons m rest ih =>
    change (markMsg k m).id :: ((markDeletedMessages rest k).map (·.id))
      = m.id :: rest.map (·.id)
    rw [ih, markMsg_id]

theorem pairwise_map_id_msg {ms : List Message} (k : ConvId)
    (h : UniqueIds (ms.map (·.id))) :
    UniqueIds ((markDeletedMessages ms k).map (·.id)) := by
  rw [map_mark_msg_ids]
  exact h

theorem findLive_mem {s : State} {id : ConvId} {c : Conversation}
    (h : findLiveConv s id = some c) :
    c ∈ s.conversations ∧ c.id = id ∧ c.deleted = false := by
  have hmem := List.mem_of_find?_eq_some h
  have hp := (List.find?_eq_some_iff_append.mp h).1
  have hp' : (c.id == id && !c.deleted) = true := hp
  simp [Bool.and_eq_true] at hp'
  exact ⟨hmem, hp'.1, hp'.2⟩

theorem findConv_mem {s : State} {id : ConvId} {c : Conversation}
    (h : findConv s id = some c) : c ∈ s.conversations ∧ c.id = id := by
  have hmem := List.mem_of_find?_eq_some h
  have hp := (List.find?_eq_some_iff_append.mp h).1
  have hp' : (c.id == id) = true := hp
  exact ⟨hmem, eq_of_beq hp'⟩

theorem findStream_mem {s : State} {id : StreamId} {st : Stream}
    (h : findStream s id = some st) : st ∈ s.streams ∧ st.id = id := by
  have hmem := List.mem_of_find?_eq_some h
  have hp := (List.find?_eq_some_iff_append.mp h).1
  have hp' : (st.id == id) = true := hp
  exact ⟨hmem, eq_of_beq hp'⟩

theorem mem_users_addUser (s : State) (u v : UserId) :
    v ∈ s.users → v ∈ (addUser s u).users := by
  intro hv
  unfold addUser
  split
  · exact hv
  · exact List.mem_cons_of_mem _ hv

theorem addUser_has (s : State) (u : UserId) : u ∈ (addUser s u).users := by
  unfold addUser
  split
  · next h => exact mem_of_contains h
  · exact List.mem_cons_self

theorem convIds_cons (c : Conversation) (s : State) :
    convIds { s with conversations := c :: s.conversations } = c.id :: convIds s :=
  rfl

theorem msgIds_cons (m : Message) (s : State) :
    msgIds { s with messages := m :: s.messages } = m.id :: msgIds s :=
  rfl

theorem addUser_conversations (s : State) (u : UserId) :
    (addUser s u).conversations = s.conversations := by
  unfold addUser; split <;> rfl

theorem addUser_messages (s : State) (u : UserId) :
    (addUser s u).messages = s.messages := by
  unfold addUser; split <;> rfl

theorem addUser_streams (s : State) (u : UserId) :
    (addUser s u).streams = s.streams := by
  unfold addUser; split <;> rfl

theorem addUser_nextConvId (s : State) (u : UserId) :
    (addUser s u).nextConvId = s.nextConvId := by
  unfold addUser; split <;> rfl

theorem addUser_nextMsgId (s : State) (u : UserId) :
    (addUser s u).nextMsgId = s.nextMsgId := by
  unfold addUser; split <;> rfl

theorem addUser_nextStreamId (s : State) (u : UserId) :
    (addUser s u).nextStreamId = s.nextStreamId := by
  unfold addUser; split <;> rfl

theorem addUser_nextTime (s : State) (u : UserId) :
    (addUser s u).nextTime = s.nextTime := by
  unfold addUser; split <;> rfl

theorem mem_marked_conv {cs : List Conversation} {k : ConvId} {c' : Conversation}
    (h : c' ∈ cs.map (markConv k)) :
    ∃ c, c ∈ cs ∧ c' = markConv k c := by
  obtain ⟨c, hc, heq⟩ := List.mem_map.mp h
  exact ⟨c, hc, heq.symm⟩

theorem mem_marked_msg {ms : List Message} {k : ConvId} {m' : Message}
    (h : m' ∈ markDeletedMessages ms k) :
    ∃ m, m ∈ ms ∧ m' = markMsg k m := by
  obtain ⟨m, hm, heq⟩ := List.mem_map.mp h
  exact ⟨m, hm, heq.symm⟩

theorem marked_conv_exists {cs : List Conversation} {k : ConvId} {c : Conversation}
    (h : c ∈ cs) : markConv k c ∈ cs.map (markConv k) :=
  List.mem_map.mpr ⟨c, h, rfl⟩

theorem unique_filter_ids {α : Type} (f : α → Nat) (p : α → Bool) (xs : List α)
    (h : UniqueIds (xs.map f)) : UniqueIds ((xs.filter p).map f) := by
  induction xs with
  | nil => exact h
  | cons x rest ih =>
    have hu := List.pairwise_cons.mp h
    by_cases hp : p x = true
    · simp [List.filter, hp]
      refine List.Pairwise.cons ?_ (ih hu.2)
      intro y hy
      have hy' : y ∈ (rest.filter p).map f := hy
      obtain ⟨a, ha, rfl⟩ := List.mem_map.mp hy'
      have haRest : a ∈ rest := (List.mem_filter.mp ha).1
      exact hu.1 (f a) (List.mem_map.mpr ⟨a, haRest, rfl⟩)
    · simp [List.filter, hp]
      exact ih hu.2

theorem map_mark_conv_times (cs : List Conversation) (k : ConvId) :
    (cs.map (markConv k)).map (·.createdAt) = cs.map (·.createdAt) := by
  induction cs with
  | nil => rfl
  | cons c rest ih =>
    change (markConv k c).createdAt :: ((rest.map (markConv k)).map (·.createdAt))
      = c.createdAt :: rest.map (·.createdAt)
    rw [ih, markConv_createdAt]

end GantryChat
