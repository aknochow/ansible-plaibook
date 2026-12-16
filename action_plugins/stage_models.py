# -*- coding: utf-8 -*-
"""Shared action plugin: per-stage model attribution from pipeline_agent_calls.

The footer (via last_run's models_by_stage) and summary.json's models
key both need "which model(s) actually served each review stage", not
"which model variables were configured": a requested alias can resolve
to a different served model (the `gpt-5.6` alias resolves to
gpt-5.6-Sol; a provider can serve a fallback), and the configured
variables deliberately under-assign (one review_*_model var covers two
lenses; a verify-continuity-audit call rides the verify model var).
pipeline_agent_calls already records the runtime-resolved model for
every dispatch, so this plugin is pure grouping over data that exists,
never a second source of truth.

Stage grouping is by the 'lens' label each dispatch site already
writes into its pipeline_agent_calls entries:
  security, review             -> lens (both lenses; they share one
                                  model variable per family today)
  verify, verify-continuity-audit -> verify
  explore                      -> explore
An unknown label is ignored for grouping but REPORTED in
``unmapped_labels`` so a new dispatch label cannot silently vanish
from the per-stage model list: the call sites print a warning, because
a stage list that quietly omits a dispatched model is exactly the
appearance-of-coverage problem this pipeline reviews for.

Values are unique model names in first-occurrence (dispatch) order, one
list per stage, so a stage that used more than one model (retries after
a provider-side model swap, or the multi-model lens dispatch of card
#52) reports every model it used rather than collapsing to the last.
"""
from __future__ import annotations

from ansible.plugins.action import ActionBase

_STAGE_BY_LENS = {
    "security": "lens",
    "review": "lens",
    "verify": "verify",
    "verify-continuity-audit": "verify",
    "explore": "explore",
}


def models_by_stage(pipeline_agent_calls: list, target: str | None = None) -> dict[str, list[str]]:
    """Group pipeline_agent_calls into per-stage unique model lists.

    See the module docstring for the lens-label-to-stage mapping and the
    ordering guarantees. Pure function so tests cover the grouping
    without an Ansible task run.
    """
    result: dict[str, list[str]] = {stage: [] for stage in ("lens", "verify", "explore")}
    for call in pipeline_agent_calls or []:
        if not isinstance(call, dict):
            continue
        if target and call.get("target") != target:
            continue
        stage = _STAGE_BY_LENS.get(str(call.get("lens") or ""))
        model = call.get("model")
        if stage is None or not model:
            continue
        if model not in result[stage]:
            result[stage].append(model)
    return result


def unmapped_labels(pipeline_agent_calls: list, target: str | None = None) -> list[str]:
    """Unique ``lens(model)`` strings for calls whose lens label has no stage mapping.

    Reported (not silently dropped) so a new dispatch label surfaces in
    the job output the first time it appears -- see the module docstring.
    """
    seen: list[str] = []
    for call in pipeline_agent_calls or []:
        if not isinstance(call, dict):
            continue
        if target and call.get("target") != target:
            continue
        label = str(call.get("lens") or "")
        model = call.get("model")
        if label and model and label not in _STAGE_BY_LENS:
            entry = f"{label}({model})"
            if entry not in seen:
                seen.append(entry)
    return seen


_REQUIRED_ARGS = frozenset(("pipeline_agent_calls",))


class ActionModule(ActionBase):
    """Group pipeline_agent_calls into per-stage unique model lists."""

    _requires_connection = False
    _VALID_ARGS = frozenset(("pipeline_agent_calls", "target"))

    def run(self, tmp=None, task_vars=None):
        if task_vars is None:
            task_vars = dict()

        result = super().run(tmp, task_vars)
        del tmp

        missing = _REQUIRED_ARGS - set(self._task.args)
        if missing:
            result["failed"] = True
            result["msg"] = "stage_models requires a 'pipeline_agent_calls' argument"
            return result

        result["changed"] = False
        result["models_by_stage"] = models_by_stage(
            self._task.args["pipeline_agent_calls"], self._task.args.get("target")
        )
        result["unmapped_labels"] = unmapped_labels(
            self._task.args["pipeline_agent_calls"], self._task.args.get("target")
        )
        return result
