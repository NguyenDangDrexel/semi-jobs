"""Shared test setup."""
import pytest

from scraper.sources import auto


@pytest.fixture(autouse=True)
def _auto_cache_in_tmp(tmp_path, monkeypatch):
    """No test may ever write state/resolved_sources.json in the repo."""
    monkeypatch.setattr(auto, "STATE_PATH", tmp_path / "state" / auto.CACHE_FILE)


@pytest.fixture(autouse=True)
def _tracker_home_in_tmp(tmp_path, monkeypatch):
    """No test may write the tracker's real settings or index (user data dir)."""
    monkeypatch.setenv("APPTRACKER_HOME", str(tmp_path / "apptracker-home"))
