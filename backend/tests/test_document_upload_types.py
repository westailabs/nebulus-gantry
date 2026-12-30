"""Upload route accepts the expanded type list and a 25 MB limit."""
import os
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.database import Base  # noqa: E402
from backend.dependencies import get_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models.user import User  # noqa: E402, F401
from backend.models.session import Session  # noqa: E402, F401
from backend.services.auth_service import AuthService  # noqa: E402


@pytest.fixture(autouse=True)
def setup_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield TestSessionLocal
    app.dependency_overrides.pop(get_db, None)
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def db(setup_db):
    session = setup_db()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def auth_cookie(db):
    auth = AuthService(db)
    user = auth.create_user("uploader@example.com", "testpass", "Uploader")
    token = auth.create_session(user.id)
    return {"session_token": token}


def _fake_doc(**overrides):
    doc = MagicMock()
    doc.id = 7
    doc.filename = overrides.get("filename", "file.bin")
    doc.content_type = overrides.get("content_type", "png")
    doc.file_size = overrides.get("file_size", 12)
    doc.chunk_count = 1
    doc.status = overrides.get("status", "ready")
    doc.error_message = overrides.get("error_message")
    doc.collection_id = None
    doc.created_at = datetime.now(timezone.utc)
    doc.user_id = 1
    return doc


def _magic_bytes(expected_type: str) -> bytes:
    return {
        "png": b"\x89PNG\r\n\x1a\n" + b"fake",
        "jpeg": b"\xff\xd8\xff" + b"fake",
        "webp": b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"fake",
        "gif": b"GIF89a" + b"fake",
        "xlsx": b"PK\x03\x04" + b"fake",
        "pptx": b"PK\x03\x04" + b"fake",
        "txt": b"fake-bytes",
    }[expected_type]


@pytest.mark.parametrize(
    "filename,mime,expected_type",
    [
        ("shot.png", "image/png", "png"),
        ("photo.jpg", "image/jpeg", "jpeg"),
        ("scan.webp", "image/webp", "webp"),
        ("anim.gif", "image/gif", "gif"),
        (
            "sheet.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "xlsx",
        ),
        (
            "deck.pptx",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "pptx",
        ),
        ("notes.txt", "text/plain", "txt"),
    ],
)
def test_upload_accepts_new_types(client, auth_cookie, filename, mime, expected_type):
    fake = _fake_doc(filename=filename, content_type=expected_type)
    with patch("backend.routers.documents.DocumentService") as mock_svc:
        mock_svc.return_value.upload_document.return_value = fake
        response = client.post(
            "/api/documents/upload",
            files={"file": (filename, _magic_bytes(expected_type), mime)},
            cookies=auth_cookie,
        )
    assert response.status_code == 200, response.text
    call = mock_svc.return_value.upload_document.call_args
    content_type = call.kwargs.get("content_type") if call.kwargs else None
    if content_type is None:
        content_type = call.args[3]
    assert content_type == expected_type


def test_upload_rejects_unsupported_type(client, auth_cookie):
    response = client.post(
        "/api/documents/upload",
        files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
        cookies=auth_cookie,
    )
    assert response.status_code == 400
    assert "Unsupported" in response.json()["detail"]


def test_upload_rejects_files_over_25mb(client, auth_cookie):
    payload = b"x" * (25 * 1024 * 1024 + 1)
    response = client.post(
        "/api/documents/upload",
        files={"file": ("big.txt", payload, "text/plain")},
        cookies=auth_cookie,
    )
    assert response.status_code == 400
    assert "25" in response.json()["detail"]


def test_upload_failed_processing_returns_explicit_error(client, auth_cookie):
    fake = _fake_doc(
        status="failed",
        error_message="Vision model is unreachable at the configured URL.",
        content_type="png",
        filename="shot.png",
    )
    with patch("backend.routers.documents.DocumentService") as mock_svc:
        mock_svc.return_value.upload_document.return_value = fake
        response = client.post(
            "/api/documents/upload",
            files={"file": ("shot.png", b"\x89PNG\r\n\x1a\n", "image/png")},
            cookies=auth_cookie,
        )
    assert response.status_code == 400
    assert "unreachable" in response.json()["detail"]


def test_upload_rejects_oversized_body(client, auth_cookie):
    payload = b"x" * (26 * 1024 * 1024 + 1)
    response = client.post(
        "/api/documents/upload",
        files={"file": ("big.txt", payload, "text/plain")},
        cookies=auth_cookie,
    )
    assert response.status_code == 400
    assert "25" in response.json()["detail"]


def test_upload_rejects_oversized_body_without_auth(client):
    payload = b"x" * (25 * 1024 * 1024 + 1)
    response = client.post(
        "/api/documents/upload",
        files={"file": ("big.txt", payload, "text/plain")},
    )
    assert response.status_code == 401


def test_upload_rejects_magic_mismatch(client, auth_cookie):
    response = client.post(
        "/api/documents/upload",
        files={"file": ("shot.png", b"not-a-png", "image/png")},
        cookies=auth_cookie,
    )
    assert response.status_code == 400
    assert "does not match" in response.json()["detail"]


def test_upload_rejects_more_than_one_file(client, auth_cookie):
    response = client.post(
        "/api/documents/upload",
        files=[
            ("file", ("a.txt", b"one", "text/plain")),
            ("file", ("b.txt", b"two", "text/plain")),
        ],
        cookies=auth_cookie,
    )
    assert response.status_code == 400
