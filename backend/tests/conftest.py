"""
Pytest configuration and shared fixtures for backend tests.
"""
import os

# Ensure module-level code in dependencies.py uses an in-memory database
# instead of creating a file-based SQLite database.
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: F401, E402


@pytest.fixture(autouse=True)
def _reset_login_rate_limit():
    """Keep failed-login counters from leaking between tests."""
    from backend.utils.rate_limit import _reset_store

    _reset_store()
    yield
    _reset_store()
