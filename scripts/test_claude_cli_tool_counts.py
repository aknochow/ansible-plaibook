"""claude_cli explore and verify count the tool calls the SDK ran inside one call.

The SDK runs Read/Grep/Glob itself, so the shared turn loops only see the
synthesized report call. The dispatch files add the SDK's own count, and
leave out StructuredOutput, which is the report itself.
"""

from pathlib import Path

import jinja2
import yaml

ROLE = Path(__file__).resolve().parent.parent / "roles" / "review"
TOOL_CALLS = [
    {"name": "Read"},
    {"name": "Grep"},
    {"name": "Glob"},
    {"name": "StructuredOutput"},
]


def _tasks(name: str) -> list:
    return yaml.safe_load((ROLE / "tasks" / name).read_text(encoding="utf-8"))


def _walk(tasks: list):
    for task in tasks:
        yield task
        for key in ("block", "rescue", "always"):
            yield from _walk(task.get(key) or [])


def _named(name: str, needle: str) -> dict:
    return next(t for t in _walk(_tasks(name)) if needle in t.get("name", ""))


def _render(expr: str, **values: object) -> str:
    env = jinja2.Environment()
    return env.from_string(expr).render(**values).strip()


def test_explore_counts_sdk_tool_calls_but_not_the_report():
    task = _named("dispatch_explore_turn_attempt_claude_cli.yml", "count the tool calls")
    count = _render(
        task["vars"]["_claude_cli_explore_sdk_tool_calls"],
        _claude_cli_explore_raw={"tool_calls": TOOL_CALLS},
    )
    assert count == "3"
    facts = task["ansible.builtin.set_fact"]
    assert set(facts) == {"explore_tool_calls_used", "pipeline_explore_tool_calls"}
    assert _render(
        facts["pipeline_explore_tool_calls"],
        pipeline_explore_tool_calls=4,
        _claude_cli_explore_sdk_tool_calls=3,
    ) == "7"


def test_verify_counts_sdk_tool_calls_but_not_the_verdict():
    task = _named("dispatch_verify_turn_attempt_claude_cli.yml", "count the tool calls")
    expr = task["ansible.builtin.set_fact"]["pipeline_verify_tool_calls"]
    assert _render(expr, pipeline_verify_tool_calls=1, _claude_cli_verify_raw={"tool_calls": TOOL_CALLS}) == "4"


def test_the_shared_loops_count_dispatched_tool_calls():
    explore = _named("explore_turn.yml", "Account for this turn's exploration tool calls")
    assert "pipeline_explore_tool_calls" in explore["ansible.builtin.set_fact"]
    verify = _named("verify_turn.yml", "Count this turn's verify tool calls")
    assert "verify_other_tool_calls | length" in verify["ansible.builtin.set_fact"]["pipeline_verify_tool_calls"]


def test_last_run_and_ledger_carry_the_counts_and_the_event():
    text = (ROLE / "tasks" / "write_last_run_files.yml").read_text(encoding="utf-8")
    assert text.count("'explore_tool_calls': pipeline_explore_tool_calls | default(0) | int") == 2
    assert text.count("'verify_tool_calls': pipeline_verify_tool_calls | default(0) | int") == 2
    assert "'rate_limit': pipeline_claude_cli_rate_limit | default(none)" in text
