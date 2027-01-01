import GantryChat.Proofs

namespace GantryChat

/- Rule 1. Isolation of reads and writes. -/

theorem findLive_of_observe {s : State} {user : UserId} {convId : ConvId}
    {conv : Conversation} {msgs : List Message}
    (h : observe s user convId = some (conv, msgs)) :
    findLiveConv s convId = some conv ∧ msgs = liveMessages s convId := by
  unfold observe at h
  cases hf : findLiveConv s convId with
  | none =>
    simp [hf] at h
  | some c =>
    by_cases ho : (c.owner == user) = true
    · simp [hf, ho] at h
      exact ⟨congrArg some h.1, h.2.symm⟩
    · simp [hf, ho] at h

theorem observe_owner {s : State} {user : UserId} {convId : ConvId}
    {conv : Conversation} {msgs : List Message}
    (h : observe s user convId = some (conv, msgs)) :
    conv.owner = user ∧ conv.deleted = false ∧ conv.id = convId := by
  have hf := (findLive_of_observe h).1
  have hlive := findLive_mem hf
  unfold observe at h
  rw [hf] at h
  by_cases ho : (conv.owner == user) = true
  · exact ⟨eq_of_beq ho, hlive.2.2, hlive.2.1⟩
  · simp [ho] at h

theorem observe_messages_owned {s : State} (hinv : Inv s)
    {user : UserId} {convId : ConvId} {conv : Conversation} {msgs : List Message}
    (hobs : observe s user convId = some (conv, msgs)) :
    ∀ m, m ∈ msgs → m.owner = user ∧ m.conversation = convId ∧ m.deleted = false := by
  have ho := observe_owner hobs
  have hlive := findLive_of_observe hobs
  intro m hm
  have hmLive : m ∈ liveMessages s convId := by
    simpa [hlive.2] using hm
  have hp := List.mem_filter.mp hmLive
  have hpred : (m.conversation == convId && !m.deleted) = true := hp.2
  simp [Bool.and_eq_true] at hpred
  have hmOk := hinv.msgOk m hp.1
  obtain ⟨c, hc, hid, hown, _, _⟩ := hmOk.2
  have hconvMem : conv ∈ s.conversations := (findLive_mem hlive.1).1
  have hcEq : c = conv :=
    unique_conv_of_id s.conversations hinv.convIdsUnique hc hconvMem
      (hid.trans (hpred.1.trans ho.2.2.symm))
  refine ⟨?_, hpred.1, hpred.2⟩
  calc
    m.owner = c.owner := hown.symm
    _ = conv.owner := by rw [hcEq]
    _ = user := ho.1

theorem observe_rejects_other_user {s : State} {user : UserId} {convId : ConvId}
    {conv : Conversation}
    (hf : findLiveConv s convId = some conv) (hne : conv.owner ≠ user) :
    observe s user convId = none := by
  unfold observe
  simp [hf]
  exact hne

theorem send_rejects_other_user {s : State} {user : UserId} {convId : ConvId}
    {conv : Conversation}
    (hf : findLiveConv s convId = some conv) (hne : conv.owner ≠ user) :
    sendMessage s user convId = s := by
  unfold sendMessage
  simp [hf, hne]

theorem start_rejects_other_user {s : State} {user : UserId} {convId : ConvId}
    {conv : Conversation}
    (hf : findLiveConv s convId = some conv) (hne : conv.owner ≠ user) :
    startReply s user convId = s := by
  unfold startReply
  simp [hf, hne]

theorem delete_rejects_other_user {s : State} {user : UserId} {convId : ConvId}
    {conv : Conversation}
    (hf : findLiveConv s convId = some conv) (hne : conv.owner ≠ user) :
    deleteConversation s user convId = s := by
  unfold deleteConversation
  simp [hf, hne]

theorem send_writes_only_owned {s : State} {user : UserId} {convId : ConvId}
    (hneq : sendMessage s user convId ≠ s) :
    ∃ conv, findLiveConv s convId = some conv ∧ conv.owner = user := by
  unfold sendMessage at hneq
  cases hf : findLiveConv s convId with
  | none =>
    simp [hf] at hneq
  | some conv =>
    by_cases ho : (conv.owner == user) = true
    · exact ⟨conv, rfl, eq_of_beq ho⟩
    · simp [hf, ho] at hneq

/- Rule 2. Deleted IDs are never handed out again. -/

theorem create_id_fresh {s : State} (hinv : Inv s) (user : UserId)
    {c : Conversation} (hc : c ∈ s.conversations) :
    c.id ≠ (addUser s user).nextConvId := by
  intro hid
  have : c.id < s.nextConvId := hinv.convIdsLt c.id (List.mem_map.mpr ⟨c, hc, rfl⟩)
  have hn : (addUser s user).nextConvId = s.nextConvId := addUser_nextConvId s user
  rw [hn] at hid
  exact Nat.lt_irrefl _ (hid ▸ this)

theorem append_id_fresh {s : State} (hinv : Inv s) {m : Message}
    (hm : m ∈ s.messages) : m.id ≠ s.nextMsgId := by
  intro hid
  have : m.id < s.nextMsgId := hinv.msgIdsLt m.id (List.mem_map.mpr ⟨m, hm, rfl⟩)
  exact Nat.lt_irrefl _ (hid ▸ this)

theorem deleted_conv_id_not_live {s : State} (hinv : Inv s)
    {c : Conversation} (hc : c ∈ s.conversations) (hd : c.deleted = true)
    {cLive : Conversation} (hf : findLiveConv s c.id = some cLive) : False := by
  have hlive := findLive_mem hf
  have : cLive = c :=
    unique_conv_of_id s.conversations hinv.convIdsUnique hlive.1 hc hlive.2.1
  rw [this, hd] at hlive
  cases hlive.2.2

theorem deleted_msg_id_stays_deleted {s : State} (hinv : Inv s)
    {m : Message} (hm : m ∈ s.messages) (hd : m.deleted = true)
    {m2 : Message} (hm2 : m2 ∈ s.messages) (hid : m2.id = m.id) :
    m2.deleted = true := by
  have : m2 = m := unique_msg_of_id s.messages hinv.msgIdsUnique hm2 hm hid
  rw [this, hd]

/- Rule 3. Delete hides messages; a late reply cannot attach to a new conversation. -/

theorem liveMessages_of_deleted {s : State} (hinv : Inv s)
    {c : Conversation} (hc : c ∈ s.conversations) (hd : c.deleted = true) :
    liveMessages s c.id = [] := by
  apply List.filter_eq_nil_iff.mpr
  intro m hm hp
  have hp' : (m.conversation == c.id && !m.deleted) = true := hp
  simp [Bool.and_eq_true] at hp'
  have hmOk := hinv.msgOk m hm
  obtain ⟨c0, hc0, hid, _, _, hdel⟩ := hmOk.2
  have hcEq : c0 = c :=
    unique_conv_of_id s.conversations hinv.convIdsUnique hc0 hc (hid.trans hp'.1)
  have hmDel : m.deleted = true := hdel (by rw [hcEq, hd])
  simp [hmDel] at hp'

theorem finish_after_delete_noop {s : State} {st : Stream}
    (hs : findStream s st.id = some st)
    (hgone : findLiveConv s st.conversation = none) :
    (finishReply s st.id).messages = s.messages := by
  unfold finishReply
  simp [hs, hgone]

theorem delete_nextConvId (s : State) (user : UserId) (convId : ConvId) :
    (deleteConversation s user convId).nextConvId = s.nextConvId := by
  unfold deleteConversation
  cases findLiveConv s convId with
  | none => rfl
  | some conv =>
    by_cases ho : (conv.owner == user) = true
    · simp [ho]
    · simp [ho]

theorem delete_streams (s : State) (user : UserId) (convId : ConvId) :
    (deleteConversation s user convId).streams = s.streams := by
  unfold deleteConversation
  cases findLiveConv s convId with
  | none => rfl
  | some conv =>
    by_cases ho : (conv.owner == user) = true
    · simp [ho]
    · simp [ho]

theorem create_streams (s : State) (user : UserId) :
    (createConversation s user).streams = s.streams := by
  unfold createConversation addUser
  split <;> rfl

theorem findLive_none_of_not_live {s : State} {id : ConvId}
    (h : findLiveConv s id = none) :
    ∀ c, c ∈ s.conversations → c.id = id → c.deleted = true := by
  intro c hc hid
  have := (List.find?_eq_none.mp h) c hc
  simp [hid] at this
  exact this

theorem addUser_findLive (s : State) (user : UserId) (id : ConvId) :
    findLiveConv (addUser s user) id = findLiveConv s id := by
  unfold addUser
  split <;> rfl

theorem create_keeps_missing_live {s : State} (hinv : Inv s) (user : UserId)
    {id : ConvId} (hgone : findLiveConv s id = none)
    (hknown : ∃ c, c ∈ s.conversations ∧ c.id = id) :
    findLiveConv (createConversation s user) id = none := by
  let s1 := addUser s user
  have hgone1 : findLiveConv s1 id = none := by
    rw [addUser_findLive]
    exact hgone
  obtain ⟨c0, hc0, hid0⟩ := hknown
  have hc0s1 : c0 ∈ s1.conversations := by
    simpa [s1, addUser_conversations] using hc0
  have hinv1 : Inv s1 := inv_addUser user hinv
  have hfresh : id ≠ s1.nextConvId := by
    intro hid
    have hlt : c0.id < s1.nextConvId :=
      hinv1.convIdsLt c0.id (List.mem_map.mpr ⟨c0, hc0s1, rfl⟩)
    rw [hid0] at hlt
    exact Nat.lt_irrefl _ (hid ▸ hlt)
  apply List.find?_eq_none.mpr
  intro c hc
  have hc' : c ∈
      ({ id := s1.nextConvId, owner := user, createdAt := s1.nextTime,
          deleted := false } : Conversation) :: s1.conversations := by
    change c ∈ (createConversation s user).conversations at hc
    simpa [createConversation, s1] using hc
  cases hc' with
  | head =>
    intro hp
    simp at hp
    exact hfresh hp.symm
  | tail _ hct =>
    exact (List.find?_eq_none.mp hgone1) c hct

/-- After delete, a later create still leaves `finishReply` with nothing
    to attach to: the no-reuse allocator gives the new conversation a
    fresh ID, so the old stream finds no live conversation. -/
theorem late_finish_after_delete_and_create_writes_nothing
    {s : State} (hinv : Inv s) (user other : UserId) (convId streamId : Nat)
    {st : Stream}
    (hs : findStream s streamId = some st)
    (hconv : st.conversation = convId)
    (hgone : findLiveConv (deleteConversation s user convId) convId = none)
    (hknown : ∃ c, c ∈ (deleteConversation s user convId).conversations ∧
      c.id = convId) :
    (finishReply
        (createConversation (deleteConversation s user convId) other)
        streamId).messages =
      (createConversation (deleteConversation s user convId) other).messages := by
  let sDel := deleteConversation s user convId
  let sNew := createConversation sDel other
  have hinvDel : Inv sDel := inv_delete user convId hinv
  have hsDel : findStream sDel streamId = some st := by
    have : sDel.streams = s.streams := delete_streams s user convId
    simpa [findStream, this] using hs
  have hsNew : findStream sNew streamId = some st := by
    have : sNew.streams = sDel.streams := create_streams sDel other
    simpa [findStream, this] using hsDel
  have hgoneNew : findLiveConv sNew convId = none :=
    create_keeps_missing_live hinvDel other hgone hknown
  have hgoneSt : findLiveConv sNew st.conversation = none := by
    simpa [hconv] using hgoneNew
  have hid : st.id = streamId := (findStream_mem hs).2
  have hsNew' : findStream sNew st.id = some st := by
    simpa [hid] using hsNew
  have hfin := finish_after_delete_noop hsNew' hgoneSt
  simpa [hid] using hfin

theorem late_reply_does_not_write_new_conversation {s : State}
    {st : Stream} (hs : findStream s st.id = some st)
    (hgone : findLiveConv s st.conversation = none) :
    ∀ m, m ∈ (finishReply s st.id).messages → m ∈ s.messages := by
  intro m hm
  have := finish_after_delete_noop hs hgone
  rwa [this] at hm

/- Reachable states inherit the three rules. -/

theorem reachable_observe_isolation {s : State} (hr : Reachable s)
    {user : UserId} {convId : ConvId} {conv : Conversation} {msgs : List Message}
    (h : observe s user convId = some (conv, msgs)) :
    conv.owner = user ∧
      ∀ m, m ∈ msgs → m.owner = user ∧ m.conversation = convId ∧ m.deleted = false :=
  ⟨(observe_owner h).1, observe_messages_owned (reachable_inv hr) h⟩

theorem reachable_deleted_ids_retired {s : State} (hr : Reachable s)
    {c : Conversation} (hc : c ∈ s.conversations) (hd : c.deleted = true) :
    findLiveConv s c.id = none := by
  cases hf : findLiveConv s c.id with
  | none => rfl
  | some cLive =>
    exact (deleted_conv_id_not_live (reachable_inv hr) hc hd hf).elim

theorem reachable_deleted_messages_unreachable {s : State} (hr : Reachable s)
    {c : Conversation} (hc : c ∈ s.conversations) (hd : c.deleted = true) :
    liveMessages s c.id = [] :=
  liveMessages_of_deleted (reachable_inv hr) hc hd

end GantryChat
