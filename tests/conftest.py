"""Shared test setup."""
import pytest

from scraper.sources import auto


@pytest.fixture(autouse=True)
def _auto_cache_in_tmp(tmp_path, monkeypatch):
    """No test may ever write state/resolved_sources.json in the repo."""
    monkeypatch.setattr(auto, "STATE_PATH", tmp_path / "state" / auto.CACHE_FILE)
