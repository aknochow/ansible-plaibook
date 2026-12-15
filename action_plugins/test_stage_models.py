# -*- coding: utf-8 -*-
"""Behavioral tests for stage_models.py.

Pure-function tests for the lens-label-to-stage grouping that backs the
footer's per-stage model line and summary.json's models key.
"""
from __future__ import annotations

from stage_models import models_by_stage


def _call(lens: str, model: str, target: str = "org/repo#1", **extra) -> dict:
    return {"target": target, "lens": lens, "model": model, **extra}


def test_all_stages_grouped_with_unique_models_in_dispatch_order():
    calls = [
        _call("security", "gpt-6-luna"),
        _call("review", "gpt-6-luna"),
        _call("explore", "gpt-6-luna"),
        _call("verify", "claude-haiku-4-5"),
        _call("verify-continuity-audit", "claude-haiku-4-5"),
        _call("verify", "claude-haiku-4-5"),  # duplicate call, must not duplicate the model
    ]
    assert models_by_stage(calls) == {
        "lens": ["gpt-6-luna"],
        "verify": ["claude-haiku-4-5"],
        "explore": ["gpt-6-luna"],
    }


def test_one_model_per_stage_preserved_in_first_occurrence_order():
    # The multi-model lens dispatch (review_lens_models) records more
    # than one lens model; both must survive, in dispatch order.
    calls = [
        _call("security", "grok-4.7"),
        _call("review", "grok-4.7"),
        _call("security", "gpt-6-luna"),
        _call("review", "gpt-6-luna"),
    ]
    assert models_by_stage(calls)["lens"] == ["grok-4.7", "gpt-6-luna"]


def test_target_filter_keeps_other_targets_calls_out():
    calls = [
        _call("security", "model-a", target="org/one#1"),
        _call("security", "model-b", target="org/two#2"),
    ]
    assert models_by_stage(calls, target="org/one#1") == {
        "lens": ["model-a"],
        "verify": [],
        "explore": [],
    }


def test_unknown_lens_label_is_ignored_not_guessed_into_a_stage():
    result = models_by_stage([_call("brand-new-stage", "model-x")])
    assert result == {"lens": [], "verify": [], "explore": []}


def test_missing_or_empty_model_entries_are_skipped():
    result = models_by_stage([
        {"target": "t", "lens": "security"},  # no model key
        {"target": "t", "lens": "review", "model": ""},  # empty model
        "not-a-dict",
    ])
    assert result == {"lens": [], "verify": [], "explore": []}


def test_empty_calls_yield_empty_stage_lists():
    assert models_by_stage([]) == {"lens": [], "verify": [], "explore": []}
    assert models_by_stage(None) == {"lens": [], "verify": [], "explore": []}
