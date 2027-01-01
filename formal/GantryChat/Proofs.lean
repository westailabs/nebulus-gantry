import GantryChat.Lemmas

namespace GantryChat

theorem unique_nil : UniqueIds ([] : List Nat) :=
  List.Pairwise.nil

theorem allLt_nil (n : Nat) : AllLt ([] : List Nat) n := by
  intro x hx
  cases hx

theorem inv_init : Inv init :=
  { convIdsUnique := unique_nil
    msgIdsUnique := unique_nil
    streamIdsUnique := unique_nil
    convTimesUnique := unique_nil
    convIdsLt := allLt_nil _
    msgIdsLt := allLt_nil _
    streamIdsLt := allLt_nil _
    convTimesLt := allLt_nil _
    convOk := fun _ hc => nomatch hc
    msgOk := fun _ hm => nomatch hm
    streamOk := fun _ hst => nomatch hst }

theorem unique_conv_of_id (cs : List Conversation)
    (hu : UniqueIds (cs.map (·.id)))
    {c1 c2 : Conversation}
    (h1 : c1 ∈ cs) (h2 : c2 ∈ cs) (hid : c1.id = c2.id) : c1 = c2 := by
  induction cs with
  | nil => cases h1
  | cons c rest ih =>
    have hu' := List.pairwise_cons.mp hu
    cases h1 with
    | head =>
      cases h2 with
      | head => rfl
      | tail _ h2t =>
        have hmem : c2.id ∈ rest.map (·.id) := List.mem_map.mpr ⟨c2, h2t, rfl⟩
        exact (hu'.1 c2.id hmem hid).elim
    | tail _ h1t =>
      cases h2 with
      | head =>
        have hmem : c1.id ∈ rest.map (·.id) := List.mem_map.mpr ⟨c1, h1t, rfl⟩
        exact (hu'.1 c1.id hmem hid.symm).elim
      | tail _ h2t =>
        exact ih hu'.2 h1t h2t

theorem unique_msg_of_id (ms : List Message)
    (hu : UniqueIds (ms.map (·.id)))
    {m1 m2 : Message}
    (h1 : m1 ∈ ms) (h2 : m2 ∈ ms) (hid : m1.id = m2.id) : m1 = m2 := by
  induction ms with
  | nil => cases h1
  | cons m rest ih =>
    have hu' := List.pairwise_cons.mp hu
    cases h1 with
    | head =>
      cases h2 with
      | head => rfl
      | tail _ h2t =>
        have hmem : m2.id ∈ rest.map (·.id) := List.mem_map.mpr ⟨m2, h2t, rfl⟩
        exact (hu'.1 m2.id hmem hid).elim
    | tail _ h1t =>
      cases h2 with
      | head =>
        have hmem : m1.id ∈ rest.map (·.id) := List.mem_map.mpr ⟨m1, h1t, rfl⟩
        exact (hu'.1 m1.id hmem hid.symm).elim
      | tail _ h2t =>
        exact ih hu'.2 h1t h2t

theorem inv_addUser {s : State} (u : UserId) (h : Inv s) : Inv (addUser s u) := by
  unfold addUser
  split
  · exact h
  · refine
      { convIdsUnique := h.convIdsUnique
        msgIdsUnique := h.msgIdsUnique
        streamIdsUnique := h.streamIdsUnique
        convTimesUnique := h.convTimesUnique
        convIdsLt := h.convIdsLt
        msgIdsLt := h.msgIdsLt
        streamIdsLt := h.streamIdsLt
        convTimesLt := h.convTimesLt
        convOk := ?_
        msgOk := ?_
        streamOk := ?_ }
    · intro c hc
      have hc0 := h.convOk c hc
      exact ⟨List.mem_cons_of_mem _ hc0.1, hc0.2⟩
    · intro m hm
      exact h.msgOk m hm
    · intro st hst
      exact h.streamOk st hst

theorem create_state (s : State) (user : UserId) :
    createConversation s user =
      { addUser s user with
        conversations :=
          { id := (addUser s user).nextConvId
            owner := user
            createdAt := (addUser s user).nextTime
            deleted := false } :: (addUser s user).conversations
        nextConvId := (addUser s user).nextConvId + 1
        nextTime := (addUser s user).nextTime + 1 } :=
  rfl

theorem inv_create {s : State} (user : UserId) (h : Inv s) :
    Inv (createConversation s user) := by
  let s1 := addUser s user
  have h1 : Inv s1 := inv_addUser user h
  rw [create_state]
  let conv : Conversation :=
    { id := s1.nextConvId, owner := user, createdAt := s1.nextTime, deleted := false }
  refine
    { convIdsUnique := ?_
      msgIdsUnique := h1.msgIdsUnique
      streamIdsUnique := h1.streamIdsUnique
      convTimesUnique := ?_
      convIdsLt := ?_
      msgIdsLt := ?_
      streamIdsLt := h1.streamIdsLt
      convTimesLt := ?_
      convOk := ?_
      msgOk := ?_
      streamOk := ?_ }
  · apply unique_cons
    · exact allLt_not_mem h1.convIdsLt
    · exact h1.convIdsUnique
  · apply unique_cons
    · exact allLt_not_mem h1.convTimesLt
    · exact h1.convTimesUnique
  · apply allLt_cons
    · exact Nat.lt_succ_self _
    · exact allLt_mono h1.convIdsLt (Nat.le_succ _)
  · exact allLt_mono h1.msgIdsLt (Nat.le_refl _)
  · apply allLt_cons
    · exact Nat.lt_succ_self _
    · exact allLt_mono h1.convTimesLt (Nat.le_succ _)
  · intro c hc
    cases hc with
    | head =>
      exact ⟨addUser_has s user, Nat.lt_succ_self _, Nat.lt_succ_self _⟩
    | tail _ hct =>
      have hc0 := h1.convOk c hct
      exact ⟨hc0.1, Nat.lt_trans hc0.2.1 (Nat.lt_succ_self _),
        Nat.lt_trans hc0.2.2 (Nat.lt_succ_self _)⟩
  · intro m hm
    have hm0 := h1.msgOk m hm
    obtain ⟨c, hc, hid, ho, hlive, hdel⟩ := hm0.2
    refine ⟨hm0.1, ?_⟩
    exact ⟨c, List.mem_cons_of_mem _ hc, hid, ho, hlive, hdel⟩
  · intro st hst
    have hs0 := h1.streamOk st hst
    obtain ⟨c, hc, hid, ho, ht⟩ := hs0.2
    refine ⟨hs0.1, ?_⟩
    exact ⟨c, List.mem_cons_of_mem _ hc, hid, ho, ht⟩

theorem append_state (s : State) (conv : Conversation) (role : Role) :
    appendMessage s conv role =
      { s with
        messages :=
          { id := s.nextMsgId
            conversation := conv.id
            owner := conv.owner
            role := role
            deleted := false } :: s.messages
        nextMsgId := s.nextMsgId + 1 } :=
  rfl

theorem inv_append {s : State} (h : Inv s) {conv : Conversation} (role : Role)
    (hc : conv ∈ s.conversations) (hlive : conv.deleted = false) :
    Inv (appendMessage s conv role) := by
  rw [append_state]
  let msg : Message :=
    { id := s.nextMsgId
      conversation := conv.id
      owner := conv.owner
      role := role
      deleted := false }
  refine
    { convIdsUnique := h.convIdsUnique
      msgIdsUnique := ?_
      streamIdsUnique := h.streamIdsUnique
      convTimesUnique := h.convTimesUnique
      convIdsLt := h.convIdsLt
      msgIdsLt := ?_
      streamIdsLt := h.streamIdsLt
      convTimesLt := h.convTimesLt
      convOk := h.convOk
      msgOk := ?_
      streamOk := h.streamOk }
  · exact unique_cons (allLt_not_mem h.msgIdsLt) h.msgIdsUnique
  · exact allLt_cons (Nat.lt_succ_self _) (allLt_mono h.msgIdsLt (Nat.le_succ _))
  · intro m hm
    cases hm with
    | head =>
      refine ⟨Nat.lt_succ_self _, ?_⟩
      refine ⟨conv, hc, rfl, rfl, ?_, ?_⟩
      · exact Or.inr hlive
      · intro hd
        cases hlive.symm.trans hd
    | tail _ hmt =>
      have hm0 := h.msgOk m hmt
      exact ⟨Nat.lt_trans hm0.1 (Nat.lt_succ_self _), hm0.2⟩

theorem inv_send {s : State} (user : UserId) (convId : ConvId) (h : Inv s) :
    Inv (sendMessage s user convId) := by
  unfold sendMessage
  cases hf : findLiveConv s convId with
  | none => exact h
  | some conv =>
    have hlive := findLive_mem hf
    by_cases ho : (conv.owner == user) = true
    · simp [ho]
      exact inv_append h .user hlive.1 hlive.2.2
    · simp [ho]
      exact h

theorem inv_start {s : State} (user : UserId) (convId : ConvId) (h : Inv s) :
    Inv (startReply s user convId) := by
  unfold startReply
  cases hf : findLiveConv s convId with
  | none => exact h
  | some conv =>
    have hlive := findLive_mem hf
    by_cases ho : (conv.owner == user) = true
    · simp [ho]
      let st : Stream :=
        { id := s.nextStreamId
          user := user
          conversation := conv.id
          createdAt := conv.createdAt }
      refine
        { convIdsUnique := h.convIdsUnique
          msgIdsUnique := h.msgIdsUnique
          streamIdsUnique := ?_
          convTimesUnique := h.convTimesUnique
          convIdsLt := h.convIdsLt
          msgIdsLt := h.msgIdsLt
          streamIdsLt := ?_
          convTimesLt := h.convTimesLt
          convOk := h.convOk
          msgOk := h.msgOk
          streamOk := ?_ }
      · exact unique_cons (allLt_not_mem h.streamIdsLt) h.streamIdsUnique
      · exact allLt_cons (Nat.lt_succ_self _) (allLt_mono h.streamIdsLt (Nat.le_succ _))
      · intro st' hst
        cases hst with
        | head =>
          refine ⟨Nat.lt_succ_self _, ?_⟩
          have howner : conv.owner = user := eq_of_beq ho
          exact ⟨conv, hlive.1, rfl, howner, rfl⟩
        | tail _ htt =>
          have hs0 := h.streamOk st' htt
          exact ⟨Nat.lt_trans hs0.1 (Nat.lt_succ_self _), hs0.2⟩
    · simp [ho]
      exact h

theorem inv_drop_stream {s : State} (streamId : StreamId) (h : Inv s) :
    Inv { s with streams := s.streams.filter (fun x => x.id != streamId) } := by
  refine
    { convIdsUnique := h.convIdsUnique
      msgIdsUnique := h.msgIdsUnique
      streamIdsUnique :=
        unique_filter_ids (fun x : Stream => x.id) (fun x => x.id != streamId) s.streams h.streamIdsUnique
      convTimesUnique := h.convTimesUnique
      convIdsLt := h.convIdsLt
      msgIdsLt := h.msgIdsLt
      streamIdsLt := ?_
      convTimesLt := h.convTimesLt
      convOk := h.convOk
      msgOk := h.msgOk
      streamOk := ?_ }
  · intro id hid
    obtain ⟨st, hst, rfl⟩ := List.mem_map.mp hid
    exact h.streamIdsLt st.id (List.mem_map.mpr ⟨st, (List.mem_filter.mp hst).1, rfl⟩)
  · intro st hst
    exact h.streamOk st (List.mem_filter.mp hst).1

theorem inv_finish {s : State} (streamId : StreamId) (h : Inv s) :
    Inv (finishReply s streamId) := by
  unfold finishReply
  cases hs : findStream s streamId with
  | none => exact h
  | some st =>
    dsimp
    let s' : State := { s with streams := s.streams.filter (fun x => x.id != streamId) }
    have h' : Inv s' := inv_drop_stream streamId h
    cases hf : findLiveConv s st.conversation with
    | none =>
      exact h'
    | some conv =>
      by_cases hok : (conv.owner == st.user && conv.createdAt == st.createdAt) = true
      · simp [hok]
        have hlive := findLive_mem hf
        exact inv_append h' .assistant hlive.1 hlive.2.2
      · simp [hok]
        exact h'

theorem inv_delete {s : State} (user : UserId) (convId : ConvId) (h : Inv s) :
    Inv (deleteConversation s user convId) := by
  unfold deleteConversation
  cases hf : findLiveConv s convId with
  | none => exact h
  | some conv =>
    have hlive := findLive_mem hf
    by_cases ho : (conv.owner == user) = true
    · simp [ho]
      refine
        { convIdsUnique := pairwise_map_id_conv convId h.convIdsUnique
          msgIdsUnique := pairwise_map_id_msg convId h.msgIdsUnique
          streamIdsUnique := h.streamIdsUnique
          convTimesUnique := ?_
          convIdsLt := ?_
          msgIdsLt := ?_
          streamIdsLt := h.streamIdsLt
          convTimesLt := ?_
          convOk := ?_
          msgOk := ?_
          streamOk := ?_ }
      · change UniqueIds ((s.conversations.map (markConv convId)).map (·.createdAt))
        rw [map_mark_conv_times]
        exact h.convTimesUnique
      · intro id hid
        obtain ⟨c', hc', rfl⟩ := List.mem_map.mp hid
        obtain ⟨c, hc, heq⟩ := mem_marked_conv hc'
        rw [heq, markConv_id]
        exact h.convIdsLt c.id (List.mem_map.mpr ⟨c, hc, rfl⟩)
      · intro id hid
        obtain ⟨m', hm', rfl⟩ := List.mem_map.mp hid
        obtain ⟨m, hm, heq⟩ := mem_marked_msg hm'
        rw [heq, markMsg_id]
        exact h.msgIdsLt m.id (List.mem_map.mpr ⟨m, hm, rfl⟩)
      · intro t ht
        obtain ⟨c', hc', rfl⟩ := List.mem_map.mp ht
        obtain ⟨c, hc, heq⟩ := mem_marked_conv hc'
        rw [heq, markConv_createdAt]
        exact h.convTimesLt c.createdAt (List.mem_map.mpr ⟨c, hc, rfl⟩)
      · intro c' hc'
        obtain ⟨c, hc, heq⟩ := mem_marked_conv hc'
        have hc0 := h.convOk c hc
        rw [heq]
        refine ⟨?_, ?_, ?_⟩
        · rw [markConv_owner]; exact hc0.1
        · rw [markConv_id]; exact hc0.2.1
        · rw [markConv_createdAt]; exact hc0.2.2
      · intro m' hm'
        obtain ⟨m, hm, heq⟩ := mem_marked_msg hm'
        have hm0 := h.msgOk m hm
        obtain ⟨c, hc, hid, hown, hliveMsg, hdel⟩ := hm0.2
        refine ⟨by rw [heq, markMsg_id]; exact hm0.1, ?_⟩
        refine ⟨markConv convId c, marked_conv_exists hc, ?_, ?_, ?_, ?_⟩
        · rw [markConv_id, heq, markMsg_conversation, hid]
        · rw [markConv_owner, heq, markMsg_owner, hown]
        · -- live message or deleted conversation
          by_cases hk : m.conversation = convId
          · exact Or.inl (by rw [heq]; exact markMsg_deleted_of_eq convId m hk)
          · have hmEq : m' = m := by rw [heq]; exact markMsg_eq_of_ne convId m hk
            have hcNe : c.id ≠ convId := by
              intro hcid
              exact hk (hid.symm.trans hcid)
            have hcEq : markConv convId c = c := markConv_eq_of_ne convId c hcNe
            rw [hmEq, hcEq]
            exact hliveMsg
        · intro hcd
          by_cases hk : m.conversation = convId
          · rw [heq]; exact markMsg_deleted_of_eq convId m hk
          · have hcNe : c.id ≠ convId := by
              intro hcid
              exact hk (hid.symm.trans hcid)
            have : (markConv convId c).deleted = c.deleted := by
              rw [markConv_eq_of_ne convId c hcNe]
            rw [this] at hcd
            have hmDel : m.deleted = true := hdel hcd
            have hmEq : m' = m := by rw [heq]; exact markMsg_eq_of_ne convId m hk
            rw [hmEq]; exact hmDel
      · intro st hst
        have hs0 := h.streamOk st hst
        obtain ⟨c, hc, hid, hown, ht⟩ := hs0.2
        refine ⟨hs0.1, ?_⟩
        refine ⟨markConv convId c, marked_conv_exists hc, ?_, ?_, ?_⟩
        · rw [markConv_id, hid]
        · rw [markConv_owner, hown]
        · rw [markConv_createdAt, ht]
    · simp [ho]
      exact h

theorem inv_apply {s : State} (a : Action) (h : Inv s) : Inv (apply s a) := by
  cases a with
  | createConversation user => exact inv_create user h
  | sendMessage user conv => exact inv_send user conv h
  | startReply user conv => exact inv_start user conv h
  | finishReply stream => exact inv_finish stream h
  | deleteConversation user conv => exact inv_delete user conv h
  | readConversation _ _ => exact h
  | exportConversation _ _ => exact h

theorem reachable_inv {s : State} (h : Reachable s) : Inv s := by
  induction h with
  | init => exact inv_init
  | step a _ ih => exact inv_apply a ih

end GantryChat
