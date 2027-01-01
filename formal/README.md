# Formal model of the Gantry chat lifecycle

This folder is a Lean 4 pilot. It models conversation create, send, stream,
delete, read, and export, then proves three data-isolation rules for every
reachable state.

**The model is not the code.** A proof here does not prove that the Python
backend is correct. The theorems talk about the Lean definitions in
`GantryChat/Model.lean`. They do not execute FastAPI, SQLAlchemy, or SQLite.

## What is proved

The checker starts from a store with two users and no conversations, then
considers every finite sequence of actions by any user, in any order,
including a delete while a reply is still streaming. For every state that
those actions can reach, the following hold.

`docs/security/invariants.md` is not on `develop` yet. Another change is
adding that file. Until it lands, the three rules are listed here and will be
linked to the numbered entries in that document.

### Rule 1. Isolation

No user can read or write another user's conversations or messages.

| Theorem | Meaning |
| --- | --- |
| `reachable_observe_isolation` | A successful read or export returns only a live conversation owned by the caller, and every returned message belongs to that caller. |
| `observe_rejects_other_user` | Read or export of another user's live conversation returns nothing. |
| `send_rejects_other_user` | Sending into another user's conversation leaves the store unchanged. |
| `start_rejects_other_user` | Starting a reply on another user's conversation leaves the store unchanged. |
| `delete_rejects_other_user` | Deleting another user's conversation leaves the store unchanged. |
| `send_writes_only_owned` | If send changes the store, the caller owned that live conversation. |

### Rule 2. No ID reuse

A deleted conversation or message ID is never handed out again.

| Theorem | Meaning |
| --- | --- |
| `create_id_fresh` | Create allocates an ID that no existing conversation already holds. |
| `append_id_fresh` | A new message ID is not already in the message list. |
| `reachable_deleted_ids_retired` | A deleted conversation ID does not name a live conversation. |
| `deleted_msg_id_stays_deleted` | A deleted message ID still names a deleted message. |

### Rule 3. Delete and late replies

After a conversation is deleted, none of its messages are reachable, and a
reply that finishes streaming after the delete cannot attach to a new
conversation.

| Theorem | Meaning |
| --- | --- |
| `reachable_deleted_messages_unreachable` | A deleted conversation has no live messages. |
| `finish_after_delete_noop` | If the streamed conversation is gone, finishing the reply writes no message. |
| `late_reply_does_not_write_new_conversation` | That late finish does not add a message to the store. |
| `finish_cannot_attach_to_new_id` | A conversation created after the stream started receives a fresh ID, not the streamed conversation's ID. |

`reachable_inv` is the supporting invariant: IDs stay unique, owners stay
consistent, and a deleted conversation's messages stay deleted.

## How the model relates to the app

The model was written after reading:

- `backend/models/conversation.py` and `backend/models/message.py`
- `backend/services/chat_service.py`
- `backend/routers/chat.py`
- `backend/services/export_service.py`

The app loads a conversation by ID and owner, captures `created_at` at the
start of send, streams the assistant reply, and saves that reply only if the
same ID, owner, and `created_at` still match. Delete is allowed while that
stream is open. Export uses the same owner check as read.

Simplifications:

- Conversations and messages keep a `deleted` flag. The app hard-deletes the
  conversation row and cascade-deletes its messages.
- Message owner is stored on the message. The `messages` table has no
  `user_id`; ownership is the parent conversation's `user_id`.
- The ID allocator never reuses an ID. SQLite `INTEGER PRIMARY KEY` without
  `AUTOINCREMENT` can reuse a rowid after delete. The app defends that case
  by matching `created_at`. This model keeps `createdAt` and also forbids
  reuse, matching rule 2 of this pilot.
- Streaming is two actions, `startReply` and `finishReply`. The HTTP handler
  saves the user message, streams tokens, then saves the assistant message.
- Message text, titles, pins, personas, RAG, long-term memory, audit rows,
  cookies, and admin bulk export are omitted.
- A user ID on an action stands for an already authenticated caller.
- Failed actions leave the state unchanged, matching a 404 or no-op.

Not covered: Python control flow, SQL isolation levels, concurrent processes,
session theft, search, pin, persona, document scope, Overlord dispatch, and
the runner.

## How to run it

Install [elan](https://github.com/leanprover/elan), then from this folder:

```bash
lake build
bash ./check.sh
```

`lean-toolchain` pins Lean `v4.37.1`. The Lake project does not depend on
Mathlib. `lakefile.toml` turns warnings into errors, so a `sorry` fails the
build. `check.sh` also fails if a `.lean` file contains `sorry` or `admit`,
or if a theorem depends on `sorryAx`.

CI runs the same check in the `formal` job.

## Optional TLA+ sketch

`tla/DeleteWhileStreaming.tla` is a small TLA+ picture of the same
delete-while-streaming race. Lean proves the three rules for every reachable
state of the Lean model. TLA+ is a better fit for writing the race as
interleaved actions and asking a model checker to search a finite instance.
Neither artifact checks the Python implementation.
