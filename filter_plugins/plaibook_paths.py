# -*- coding: utf-8 -*-
"""Expose plaibook's XDG data and cache paths to review playbooks.

``'cache' | plaibook_dir`` is ``$XDG_CACHE_HOME/ansible-plaibook`` (default
``~/.cache/ansible-plaibook``). ``'data' | plaibook_dir`` is
``$XDG_DATA_HOME/ansible-plaibook`` (default
``~/.local/share/ansible-plaibook``). ``plai`` computes the same paths from
``plaibook/paths.py``, so both read the same environment the same way.
"""

from __future__ import annotations

import os

try:
    from plaibook import paths as _paths
except ImportError:  # pragma: no cover - exercised by test_plaibook_paths_filter
    # AAP and ansible-navigator run review.yml from the checkout inside the
    # execution environment, where the plaibook package is not installed.
    # plaibook/paths.py imports only the standard library.
    import importlib.util

    _sibling = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "plaibook", "paths.py"))
    _spec = importlib.util.spec_from_file_location("_plaibook_paths_filter", _sibling)
    if _spec is None or _spec.loader is None or not os.path.isfile(_sibling):
        raise
    _paths = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_paths)


def plaibook_dir(kind: str) -> str:
    if kind == "cache":
        return str(_paths.cache_dir())
    if kind == "data":
        return str(_paths.data_dir())
    if kind == "legacy_reviews":
        return str(_paths.legacy_reviews_dir())
    raise ValueError(f"plaibook_dir: unknown kind {kind!r}; expected cache, data or legacy_reviews")


class FilterModule:
    def filters(self):
        return {"plaibook_dir": plaibook_dir}
