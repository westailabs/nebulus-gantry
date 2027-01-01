#!/usr/bin/env bash
# Build the Lean model and fail on incomplete proofs.
set -euo pipefail

cd "$(dirname "$0")"

lake build

if grep -RInE --include='*.lean' '\b(sorry|admit)\b' .; then
  echo "Found sorry or admit in the Lean sources." >&2
  exit 1
fi

axioms="$(
  lake env lean --stdin <<'EOF'
import GantryChat
#print axioms GantryChat.reachable_inv
#print axioms GantryChat.reachable_observe_isolation
#print axioms GantryChat.reachable_deleted_ids_retired
#print axioms GantryChat.reachable_deleted_messages_unreachable
#print axioms GantryChat.finish_after_delete_noop
#print axioms GantryChat.finish_cannot_attach_to_new_id
#print axioms GantryChat.create_id_fresh
EOF
)"

printf '%s\n' "$axioms"

if printf '%s\n' "$axioms" | grep -q 'sorryAx'; then
  echo "A theorem depends on sorryAx." >&2
  exit 1
fi
