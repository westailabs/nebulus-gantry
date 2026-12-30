"""
Pytest configuration and shared fixtures for backend tests.
"""
import os

# Ensure module-level code in dependencies.py uses an in-memory database
# instead of creating a file-based SQLite database.
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: F401, E402


@pytest.fixture(autouse=True)
def _plan_patch_root(tmp_path):
    """Keep raw plan patches inside the test temp directory."""
    previous = os.environ.get("GANTRY_PLAN_ROOT")
    previous_sweep = os.environ.get("GANTRY_PLAN_SWEEP")
    os.environ["GANTRY_PLAN_ROOT"] = str(tmp_path / "plans")
    os.environ["GANTRY_PLAN_SWEEP"] = "0"
    yield
    if previous is None:
        os.environ.pop("GANTRY_PLAN_ROOT", None)
    else:
        os.environ["GANTRY_PLAN_ROOT"] = previous
    if previous_sweep is None:
        os.environ.pop("GANTRY_PLAN_SWEEP", None)
    else:
        os.environ["GANTRY_PLAN_SWEEP"] = previous_sweep


@pytest.fixture(autouse=True)
def _reset_login_rate_limit():
    """Keep failed-login counters from leaking between tests."""
    from backend.utils.rate_limit import _reset_store

    _reset_store()
    yield
    _reset_store()
