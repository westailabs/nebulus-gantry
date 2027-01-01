# Formal model of the Gantry chat lifecycle

This folder is a Lean 4 pilot. It models conversation create, send, stream,
delete, read, and export, then proves data-isolation rules for reachable
states of those models.

**The model is not the code.** A proof here does not prove that the Python
backend is correct. The theorems talk about the Lean definitions in
`GantryChat/Model.lean` and `GantryChat/Reuse.lean`. They do not execute
FastAPI, SQLAlchemy, or SQLite.

**Drift between the model and the code is not detected.** CI builds the Lean
project and audits its proofs. It does not compare those definitions with
`backend/` or fail when the Python path changes.

## What is proved

The no-reuse checker starts from a store with two users and no conversations,
then considers every finite sequence of actions by any user, in any order,
including a delete while a reply is still streaming.

`docs/security/invariants.md` is not on `develop`. The rules below are listed
here only.

### Distinct timestamps

Every create in both Lean models assigns `createdAt := nextTime` and then
increments `nextTime`. Reachable timestamps therefore never collide. That is
an assumption of the model, not a fact about the app.

The real app stores wall-clock `created_at`. A same-time collision was
reproduced on PR #36: a deleted conversation ID came back with the same
timestamp, and a late write matched. The reuse model records that hole in
`Reuse.late_writes_succeed_when_reused_id_shares_timestamp`: when the reused
ID also shares the captured timestamp, both the late send and the late
`finishReply` succeed.

The timestamp check is not the real fix. The real fix is never reusing IDs.
PR #42 does that with SQLite `AUTOINCREMENT` and documents the rule in
`docs/security/invariants.md`. That file is not on `develop` yet, so this
README does not link it.

### No-reuse allocator (`GantryChat/Model.lean`)

This variant never hands a deleted ID out again. That is stronger than
SQLite `INTEGER PRIMARY KEY` without `AUTOINCREMENT`.

#### Rule 1. Isolation

No user can read or write another user's conversations or messages in this
model. Read and export are the same `observe` function here.

| Theorem | Meaning |
| --- | --- |
| `reachable_observe_isolation` | A successful read or export returns only a live conversation owned by the caller, and every returned message belongs to that caller. |
| `observe_rejects_other_user` | Read or export of another user's live conversation returns nothing. |
| `send_rejects_other_user` | Sending into another user's conversation leaves the store unchanged. |
| `start_rejects_other_user` | Starting a reply on another user's conversation leaves the store unchanged. |
| `delete_rejects_other_user` | Deleting another user's conversation leaves the store unchanged. |
| `send_writes_only_owned` | If send changes the store, the caller owned that live conversation. |

#### Rule 2. No ID reuse

A deleted conversation or message ID is never handed out again.

| Theorem | Meaning |
| --- | --- |
| `create_id_fresh` | Create allocates an ID that no existing conversation already holds. |
| `append_id_fresh` | A new message ID is not already in the message list. |
| `reachable_deleted_ids_retired` | A deleted conversation ID does not name a live conversation. |
| `deleted_msg_id_stays_deleted` | A deleted message ID still names a deleted message. |

#### Rule 3. Delete and late replies

After a conversation is deleted, none of its messages are reachable, and a
reply that finishes streaming after the delete writes nothing.

| Theorem | Meaning |
| --- | --- |
| `reachable_deleted_messages_unreachable` | A deleted conversation has no live messages. |
| `finish_after_delete_noop` | If the streamed conversation is gone, finishing the reply writes no message. |
| `late_reply_does_not_write_new_conversation` | That late finish does not add a message to the store. |
| `late_finish_after_delete_and_create_writes_nothing` | After delete, a later create still leaves `finishReply` with no live conversation to write to, because the new conversation gets a fresh ID. |

`reachable_inv` is the supporting invariant: IDs stay unique, owners stay
consistent, and a deleted conversation's messages stay deleted.

### Reuse allocator (`GantryChat/Reuse.lean`)

This variant hard-deletes a conversation and can hand the same ID out again.
**Rule 2 is false here.** That is a finding, not a weakened theorem:
`deleted_id_can_be_handed_out_again` exhibits a deleted ID that becomes live
for another owner.

When the reused row gets a fresh timestamp, isolation depends on
`(id, owner, createdAt)`. The same-owner examples show that the `createdAt`
check, not the owner check, is what blocks the late write:

| Theorem | Meaning |
| --- | --- |
| `Reuse.send_writes_nothing_when_createdAt_differs` | Send writes nothing when the live conversation's `createdAt` differs from the captured value. |
| `Reuse.finish_writes_nothing_when_createdAt_differs` | `finishReply` writes nothing when the live conversation's `createdAt` differs from the stream token. |
| `Reuse.send_writes_nothing_when_owner_differs` | Send writes nothing when the live conversation has another owner. |
| `Reuse.finish_writes_nothing_when_owner_differs` | `finishReply` writes nothing when the live conversation has another owner. |
| `Reuse.observe_owner` | A successful observe returns a conversation owned by the caller. |
| `Reuse.observe_rejects_other_user` | Observe of another user's live conversation returns nothing. |
| `Reuse.late_send_after_reuse_writes_nothing` | After reuse by another owner, a send that still carries the old `createdAt` writes nothing. |
| `Reuse.late_finish_after_reuse_writes_nothing` | After reuse by another owner, a late `finishReply` from the previous generation writes nothing. |
| `Reuse.late_send_after_same_owner_reuse_writes_nothing` | The same owner recreates the ID with a newer timestamp; the late send still writes nothing. |
| `Reuse.late_finish_after_same_owner_reuse_writes_nothing` | The same owner recreates the ID with a newer timestamp; the late finish still writes nothing. |
| `Reuse.late_writes_succeed_when_reused_id_shares_timestamp` | If the reused ID also shares the captured timestamp, both late writes succeed. |

## How the model relates to the app

The model was written after reading:

- `backend/models/conversation.py` and `backend/models/message.py`
- `backend/services/chat_service.py`
- `backend/routers/chat.py`
- `backend/services/export_service.py`

The app loads a conversation by ID and owner, captures `created_at` at the
start of send, streams the assistant reply, and saves that reply only if the
same ID, owner, and `created_at` still match. Delete is allowed while that
stream is open.

**Export is not the same check as read.** `export_service._get_conversation_with_messages`
loads the conversation by ID and owner, then loads messages with a second
query filtered only by `conversation_id`. That is issue #39. The Lean
`observe` function scopes messages to the conversation it just authorized.
It does not model that second query.

Simplifications:

- The no-reuse model keeps a `deleted` flag. The app hard-deletes the
  conversation row and cascade-deletes its messages. The reuse model
  hard-deletes.
- Message owner is stored on the message. The `messages` table has no
  `user_id`; ownership is the parent conversation's `user_id`.
- The no-reuse allocator never reuses an ID. SQLite can reuse a rowid after
  delete. The reuse allocator can. The ordinary Lean create path always
  bumps the timestamp, so the `createdAt` check blocks a late write only
  while timestamps stay distinct.
- Streaming is two actions, `startReply` and `finishReply`. The HTTP handler
  saves the user message, streams tokens, then saves the assistant message.
- Message text, titles, pins, personas, RAG, long-term memory, audit rows,
  cookies, and admin bulk export are omitted.
- A user ID on an action stands for an already authenticated caller.
- Failed actions leave the state unchanged, matching a 404 or no-op.

Delete paths the model does not cover:

- Welcome-screen cleanup through `DELETE /conversations/{id}/if-empty`
  (`delete_conversation_if_empty`). That path deletes an owned conversation
  only when it is still empty and still matches a snapshot of title, pin,
  persona, document scope, and `updated_at`.

Not covered: Python control flow, SQL isolation levels, concurrent processes,
session theft, search, pin, persona, document scope, Overlord dispatch, and
the runner.

## How to run it

Install Lean `v4.37.1`, then from this folder:

```bash
python3 ./check.py
python3 -m unittest test_check.py
```

`python3 ./check.py --help` prints usage and exits. `--dry-run` prints the
planned checks and does not build or audit.

`lean-toolchain` pins Lean `v4.37.1`. The Lake project does not depend on
Mathlib. `lakefile.toml` turns warnings into errors, so a `sorry` fails the
build. `check.py` also:

- parses `lakefile.toml` with `tomllib` and rejects `lakefile.lean`, extra
  libraries, `srcDir`, `roots`, and any other key or option that is not on
  the approved allowlist
- fails if any `.lean` file under `formal/` is not imported by `GantryChat`
- rejects `set_option debug.*` after replacing comments with spaces,
  blanking string contents, and collapsing whitespace, because those
  options are not stored in the compiled environment or in the `.olean`
- builds the project
- enumerates every module in this package from the built `.olean` files,
  not from the `GantryChat` name prefix
- audits every theorem, definition, abbreviation, instance, and opaque
  declaration from every package module, regardless of namespace
- rejects any axiom declared in a project module
- fails if a collected axiom is anything other than `propext`,
  `Classical.choice`, or `Quot.sound`
- runs `lean4checker` or `leanchecker` on every package module

CI runs the gate tests and the same check in the `formal` job.

## Optional TLA+ sketch

`tla/DeleteWhileStreaming.tla` is an **unchecked sketch** of the same
delete-while-streaming race. `Finish` attempts to write a message and writes
only when the conversation is still live and still owned by the streaming
user. `NoLateAttach` says every stored message belongs to a live
conversation. CI does not run TLC on this file. Neither artifact checks the
Python implementation.
