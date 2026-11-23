"""
tests/conftest.py — Pytest configuration and shared test fixtures
Ensures:
  - Isolated test database per test session/run via SEARCHY_DB
  - Isolated test profile via PROFILE_PATH
  - Tests do not touch or modify the production searchy.db or profile.json
"""
import os
import pytest
from pathlib import Path


@pytest.fixture(autouse=True)
def isolate_test_environment(tmp_path, monkeypatch):
    """Automatically redirects database and profile to temporary directory for test isolation."""
    test_db = tmp_path / "test_searchy.db"
    test_profile = tmp_path / "test_profile.json"

    monkeypatch.setenv("SEARCHY_DB", str(test_db))
    monkeypatch.setenv("PROFILE_PATH", str(test_profile))

    from database.db import init_db
    init_db(str(test_db))

    yield
