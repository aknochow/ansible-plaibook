# -*- coding: utf-8 -*-
"""Where plaibook keeps its files. Standard library only.

- Data, kept until you delete it: ``$XDG_DATA_HOME/ansible-plaibook``
  (default ``~/.local/share/ansible-plaibook``). Reports are in
  ``reviews/``, and the run ledger is in ``ledger/``.
- Cache, safe to delete: ``$XDG_CACHE_HOME/ansible-plaibook`` (default
  ``~/.cache/ansible-plaibook``). It holds clones, logs, collections, and
  ``last_run.<run_id>.json``.

The same defaults apply on macOS. An XDG variable that is unset, empty, or
not an absolute path is ignored, as the XDG Base Directory spec says.

Before these paths, reports were written to ``~/reviews`` and the ledger to
``~/.cache/ansible-plaibook/ledger``. :func:`legacy_reviews_dir` and
:func:`legacy_ledger_dir` name those. Prior-round briefings read the old
reports until ``plai prune --migrate`` moves them.

``filter_plugins/plaibook_paths.py`` loads this file so review.yml computes
the same paths without the plaibook package installed.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

APP_DIRNAME = "ansible-plaibook"
REVIEWS_DIRNAME = "reviews"
LEDGER_DIRNAME = "ledger"

_KINDS = {
    "cache": ("XDG_CACHE_HOME", (".cache",)),
    "data": ("XDG_DATA_HOME", (".local", "share")),
}


def base_dir(kind: str, home: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """The XDG base directory for *kind* (``cache`` or ``data``), without the app name.

    When *home* is given, the XDG variable is ignored: the caller is naming
    a home of its own, such as a test directory or a container's home.
    """
    try:
        variable, fallback = _KINDS[kind]
    except KeyError:
        raise ValueError(f"unknown plaibook directory kind {kind!r}; expected cache or data") from None
    if home is None:
        environ = os.environ if env is None else env
        value = (environ.get(variable) or "").strip()
        if value and os.path.isabs(value):
            return Path(value)
        home = Path(environ.get("HOME") or Path.home())
    return Path(home).joinpath(*fallback)


def cache_dir(home: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    return base_dir("cache", home, env) / APP_DIRNAME


def data_dir(home: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    return base_dir("data", home, env) / APP_DIRNAME


def reviews_dir(home: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Default ``review_output_base``: one directory per target, one per review."""
    return data_dir(home, env) / REVIEWS_DIRNAME


def ledger_dir(home: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Default ``review_run_ledger_dir``: one ``<host>.jsonl`` per machine."""
    return data_dir(home, env) / LEDGER_DIRNAME


def _home(home: Path | None, env: Mapping[str, str] | None) -> Path:
    if home is not None:
        return Path(home)
    environ = os.environ if env is None else env
    return Path(environ.get("HOME") or Path.home())


def legacy_reviews_dir(home: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Where reports went before XDG paths: ``~/reviews``."""
    return _home(home, env) / REVIEWS_DIRNAME


def legacy_ledger_dir(home: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Where the ledger went before XDG paths: ``~/.cache/ansible-plaibook/ledger``."""
    return _home(home, env) / ".cache" / APP_DIRNAME / LEDGER_DIRNAME
