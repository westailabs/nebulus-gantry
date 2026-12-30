"""S8 secret scan, approval masking, and plan.diff lifecycle."""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.services.redact import redact_explicit_secrets  # noqa: E402
from backend.services.runner.diffs import (  # noqa: E402
    approval_diff_view,
    diff_secret_warnings,
    make_file_diff,
    mask_diff_record,
    refuse_added_secrets,
    removed_secret_notices,
)
from backend.services.runner.errors import RunnerError  # noqa: E402

_GHP = "ghp_" + ("A" * 24)
_PAT = "github_pat_" + ("B" * 24)
_JWT = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
    "signaturepartxx"
)
_AKIA = "AKIAIOSFODNN7EXAMPLE"
_PEM = "-----BEGIN PRIVATE KEY-----"


def _added(path: str, line: str) -> str:
    return make_file_diff(path, None, line if line.endswith("\n") else line + "\n")


@pytest.mark.parametrize(
    "line",
    [
        f"token {_GHP}",
        f"token {_PAT}",
        _PEM,
        f"auth {_JWT}",
        f"key {_AKIA}",
        'password = "literal"',
    ],
)
def test_plus_line_high_confidence_secret_is_refused(line):
    with pytest.raises(RunnerError, match="secret") as caught:
        refuse_added_secrets(_added("notes.txt", line))
    assert _GHP not in str(caught.value)
    assert "literal" not in str(caught.value)


@pytest.mark.parametrize(
    "line",
    [
        "token = request.headers.get('X')",
        "API_KEY=$API_KEY",
        "secret: see docs",
    ],
)
def test_plus_line_benign_secret_words_are_not_refused(line):
    refuse_added_secrets(_added("app.py", line))
    assert diff_secret_warnings(_added("app.py", line)) == []


def test_deleted_and_context_secrets_are_not_refused():
    token = "ghp_" + ("C" * 24)
    deleted = make_file_diff("notes.txt", f"token {token}\nkeep\n", "keep\n")
    refuse_added_secrets(deleted)
    context = make_file_diff(
        "notes.txt",
        f"token {token}\nkeep\n",
        f"token {token}\nchanged\n",
    )
    refuse_added_secrets(context)


def test_weaker_added_secret_only_warns():
    diff = _added("app.py", 'db_password = "hunter2-not-a-token"')
    refuse_added_secrets(diff)
    warnings = diff_secret_warnings(diff)
    assert warnings
    assert all("hunter2-not-a-token" not in item for item in warnings)


def test_removed_secret_notice_masks_value():
    token = "ghp_" + ("D" * 24)
    diff = make_file_diff("notes.txt", f"token {token}\n", "clean\n")
    notices = removed_secret_notices(diff)
    assert notices
    joined = "\n".join(notices)
    assert "This change removes a secret at notes.txt:" in joined
    assert "It stays in git history, so rotate it." in joined
    assert token not in joined


def test_approval_view_masks_minus_and_context_but_not_plus():
    old = "ghp_" + ("E" * 24)
    new = "ghp_" + ("F" * 24)
    diff = make_file_diff(
        "notes.txt",
        f"keep {old}\nold {old}\n",
        f"keep {old}\nnew {new}\n",
    )
    view = approval_diff_view(diff)
    assert new in view
    assert old not in view
    assert "ghp_[REDACTED]" in view


def test_record_mask_hides_plus_line_secrets():
    diff = _added("notes.txt", f"token {_GHP}")
    masked = mask_diff_record(diff)
    assert _GHP not in masked
    assert "ghp_[REDACTED]" in masked


def test_underscore_prefixed_token_is_redacted():
    raw = f"file_ghp_{'A' * 24}.txt"
    assert "ghp_" + ("A" * 24) not in redact_explicit_secrets(raw)


def test_quoted_path_error_does_not_echo_path():
    from backend.services.runner.diffs import diff_paths
    from backend.services.runner.errors import InvalidDiffError

    secret_path = f'"{_GHP}.txt"'
    diff = (
        f"diff --git a/{secret_path} b/{secret_path}\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ b/{secret_path}\n"
        "@@ -0,0 +1 @@\n"
        "+ok\n"
    )
    with pytest.raises(InvalidDiffError) as caught:
        diff_paths(diff)
    message = str(caught.value)
    assert _GHP not in message
    assert secret_path not in message
