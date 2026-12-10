# -*- coding: utf-8 -*-
"""Expose ``plaibook.version_text()`` to review playbooks."""

from __future__ import annotations

import os

try:
    from plaibook import version_text
except ImportError:  # pragma: no cover - exercised by test_plaibook_version_filter
    # AAP and ansible-navigator run review.yml from the checkout inside the
    # execution environment, where the plaibook package is not installed.
    # plaibook/__init__.py imports only the standard library.
    import importlib.util

    _sibling = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "plaibook", "__init__.py"))
    _spec = importlib.util.spec_from_file_location("_plaibook_version_filter", _sibling)
    if _spec is None or _spec.loader is None or not os.path.isfile(_sibling):
        raise
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    version_text = _mod.version_text


def plaibook_version_line(_unused: str = "") -> str:
    return version_text()


class FilterModule:
    def filters(self):
        return {"plaibook_version_line": plaibook_version_line}
