"""Pytest configuration: isolate generation cache from the static repository DB."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_openflow_static_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Route default cache lookups to an isolated tmp_path DB and arm the hard test guard."""
    monkeypatch.setenv("OPENFLOW_TEST_MODE", "1")
    monkeypatch.setenv("OPENFLOW_CACHE_FILE", str(tmp_path / "pytest_openflow_cache.db"))
