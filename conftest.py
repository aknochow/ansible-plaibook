"""Root pytest configuration shared by every test directory.

Tests that build throwaway git repositories must not pick up the
developer's global or system git config (commit/tag signing, hooks,
templates, identity). The identity and config isolation below applies
for the whole session and is restored afterwards.
"""

import os
from pathlib import Path

import pytest

_HERMETIC_GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test Author",
    "GIT_AUTHOR_EMAIL": "test-author@example.com",
    "GIT_COMMITTER_NAME": "Test Committer",
    "GIT_COMMITTER_EMAIL": "test-committer@example.com",
}


@pytest.fixture(scope="session", autouse=True)
def _hermetic_git_config():
    mp = pytest.MonkeyPatch()
    for key, value in _HERMETIC_GIT_ENV.items():
        mp.setenv(key, value)
    try:
        yield
    finally:
        mp.undo()


@pytest.fixture(autouse=True)
def _default_xdg_data_and_cache(monkeypatch):
    """A developer's own XDG_DATA_HOME or XDG_CACHE_HOME must not move test paths."""
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)


@pytest.fixture(autouse=True)
def _no_pruning_of_the_real_cache(monkeypatch):
    """plai review prunes ~/.cache/ansible-plaibook; never the developer's own during tests.

    A test that wants pruning passes ``home`` to prune_run_files or start_run.
    """
    try:
        from plaibook import retention
    except ImportError:
        return
    real_dir = retention.last_run_dir
    real_start = retention.start_run

    def guarded_dir(home=None):
        return real_dir(home) if home is not None else Path(os.devnull) / "no-cache"

    def guarded_start(days, home=None):
        return real_start(days, home) if home is not None else (retention.PruneResult(), None)

    monkeypatch.setattr(retention, "last_run_dir", guarded_dir)
    monkeypatch.setattr(retention, "start_run", guarded_start)
