"""The claude_cli lenses run as two async jobs, as the other families' do."""

from pathlib import Path

import jinja2
import yaml

ROLE = Path(__file__).resolve().parent.parent / "roles" / "review"


def _tasks(name: str) -> list:
    return yaml.safe_load((ROLE / "tasks" / name).read_text(encoding="utf-8"))


def _render(expr: str, **values: object) -> str:
    return jinja2.Environment().from_string(expr).render(**values)


def test_async_limit_covers_the_module_timeout():
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text(encoding="utf-8"))
    expr = defaults["review_claude_cli_lens_async_seconds"]
    assert _render(expr, review_claude_cli_timeout=900.0) == "960"
    assert _render(expr, review_claude_cli_timeout=1800.0) == "1860"


def _lens_block(tasks: list) -> dict:
    return next(t for t in tasks if "block" in t and "always" in t)


def test_both_lenses_are_async_jobs_and_both_are_waited_on():
    block = _lens_block(_tasks("dispatch_lens_claude_cli.yml"))["block"]
    jobs = [t for t in block if "aknochow.claude.agent" in t]
    assert len(jobs) == 2
    assert all(t.get("poll") == 0 for t in jobs)
    assert {t["async"] for t in jobs} == {"{{ review_claude_cli_lens_async_seconds }}"}
    assert [t["register"] for t in jobs] == ["_claude_cli_security_job", "_claude_cli_review_job"]

    wait = next(t for t in block if "ansible.builtin.async_status" in t)
    assert wait["loop"] == ["{{ _claude_cli_security_job }}", "{{ _claude_cli_review_job }}"]
    assert wait["failed_when"] is False
    retries = _render(wait["retries"], review_claude_cli_lens_async_seconds="960")
    assert int(retries) * wait["delay"] >= 960


def test_job_files_are_removed_even_when_a_dispatch_or_the_wait_fails():
    tasks = _tasks("dispatch_lens_claude_cli.yml")
    block = _lens_block(tasks)
    # Both dispatches sit in the block, so a failed Review dispatch still
    # reaches the cleanup for a Security job that already started.
    assert sum("aknochow.claude.agent" in t for t in block["block"]) == 2
    settle, cleanup = block["always"]
    # A running job writes its file when it ends, so the cleanup waits for it.
    assert "mode" not in settle["ansible.builtin.async_status"]
    assert settle["loop"] == ["{{ _claude_cli_security_job }}", "{{ _claude_cli_review_job }}"]
    assert settle["when"] == "item.ansible_job_id is defined"
    assert settle["failed_when"] is False
    assert int(_render(settle["retries"], review_claude_cli_lens_async_seconds="960")) * settle["delay"] >= 960
    assert cleanup["ansible.builtin.async_status"]["mode"] == "cleanup"
    assert cleanup["loop"] == ["{{ _claude_cli_security_job }}", "{{ _claude_cli_review_job }}"]
    assert cleanup["when"] == "item.ansible_job_id is defined"
    assert cleanup["failed_when"] is False
    # The job facts are cleared first, so a job id from an earlier target
    # is never cleaned up again.
    reset = tasks[tasks.index(block) - 1]["ansible.builtin.set_fact"]
    assert reset == {"_claude_cli_security_job": {}, "_claude_cli_review_job": {}}


def test_limits_are_checked_before_any_failure_is_re_raised():
    tasks = _tasks("claude_cli_lens_jobs_check.yml")
    includes = [t for t in tasks if t.get("ansible.builtin.include_tasks") == "claude_cli_limit_stop.yml"]
    reraise = ["claude_cli_reraise" in t["vars"] for t in includes]
    assert reraise == [False, False, True, True]
