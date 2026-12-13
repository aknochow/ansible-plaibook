# -*- coding: utf-8 -*-
"""plaibook's XDG data and cache paths, and the playbook filter that repeats them."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from plaibook import paths, playbook, task_failures

ROOT = Path(__file__).resolve().parent.parent


def _filter_module():
    source = ROOT / "filter_plugins" / "plaibook_paths.py"
    spec = importlib.util.spec_from_file_location("_test_plaibook_paths_filter", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_defaults_without_xdg(tmp_path):
    env = {"HOME": str(tmp_path)}
    assert paths.cache_dir(env=env) == tmp_path / ".cache" / "ansible-plaibook"
    assert paths.data_dir(env=env) == tmp_path / ".local" / "share" / "ansible-plaibook"
    assert paths.reviews_dir(env=env) == tmp_path / ".local" / "share" / "ansible-plaibook" / "reviews"
    assert paths.ledger_dir(env=env) == tmp_path / ".local" / "share" / "ansible-plaibook" / "ledger"


def test_absolute_xdg_values_win(tmp_path):
    env = {"HOME": str(tmp_path / "home"), "XDG_CACHE_HOME": str(tmp_path / "c"), "XDG_DATA_HOME": str(tmp_path / "d")}
    assert paths.cache_dir(env=env) == tmp_path / "c" / "ansible-plaibook"
    assert paths.reviews_dir(env=env) == tmp_path / "d" / "ansible-plaibook" / "reviews"


@pytest.mark.parametrize("value", ["", "   ", "relative/dir", "~/data"])
def test_empty_or_relative_xdg_values_are_ignored(tmp_path, value):
    env = {"HOME": str(tmp_path), "XDG_CACHE_HOME": value, "XDG_DATA_HOME": value}
    assert paths.cache_dir(env=env) == tmp_path / ".cache" / "ansible-plaibook"
    assert paths.data_dir(env=env) == tmp_path / ".local" / "share" / "ansible-plaibook"


def test_an_explicit_home_ignores_xdg(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "elsewhere"))
    assert paths.cache_dir(tmp_path / "h") == tmp_path / "h" / ".cache" / "ansible-plaibook"
    assert playbook.last_run_dir(tmp_path / "h") == tmp_path / "h" / ".cache" / "ansible-plaibook"


def test_last_run_dir_follows_xdg_cache_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "c"))
    assert playbook.last_run_dir() == tmp_path / "c" / "ansible-plaibook"
    assert playbook.last_run_path("abc") == tmp_path / "c" / "ansible-plaibook" / "last_run.abc.json"


def test_legacy_paths(tmp_path):
    env = {"HOME": str(tmp_path), "XDG_DATA_HOME": str(tmp_path / "d")}
    assert paths.legacy_reviews_dir(env=env) == tmp_path / "reviews"
    assert paths.legacy_ledger_dir(env=env) == tmp_path / ".cache" / "ansible-plaibook" / "ledger"


def test_unknown_kind():
    with pytest.raises(ValueError):
        paths.base_dir("config")


@pytest.mark.parametrize("xdg", [False, True])
def test_filter_and_callback_copies_agree_with_plaibook(tmp_path, monkeypatch, xdg):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if xdg:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "c"))
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "d"))
    plaibook_dir = _filter_module().FilterModule().filters()["plaibook_dir"]
    assert plaibook_dir("cache") == str(paths.cache_dir())
    assert plaibook_dir("data") == str(paths.data_dir())
    assert plaibook_dir("legacy_reviews") == str(tmp_path / "home" / "reviews")
    assert task_failures._cache_dir() == str(paths.cache_dir())
    with pytest.raises(ValueError):
        plaibook_dir("tmp")
