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


def test_both_lenses_are_async_jobs_and_both_are_waited_on():
    tasks = _tasks("dispatch_lens_claude_cli.yml")
    jobs = [t for t in tasks if "aknochow.claude.agent" in t]
    assert len(jobs) == 2
    assert all(t.get("poll") == 0 for t in jobs)
    assert {t["async"] for t in jobs} == {"{{ review_claude_cli_lens_async_seconds }}"}
    assert [t["register"] for t in jobs] == ["_claude_cli_security_job", "_claude_cli_review_job"]

    block = next(t for t in tasks if "block" in t and "always" in t)
    wait = next(t for t in block["block"] if "ansible.builtin.async_status" in t)
    assert wait["loop"] == ["{{ _claude_cli_security_job }}", "{{ _claude_cli_review_job }}"]
    assert wait["failed_when"] is False
    retries = _render(wait["retries"], review_claude_cli_lens_async_seconds="960")
    assert int(retries) * wait["delay"] >= 960


def test_job_files_are_removed_even_when_the_wait_fails():
    tasks = _tasks("dispatch_lens_claude_cli.yml")
    block = next(t for t in tasks if "block" in t and "always" in t)
    cleanup = block["always"][0]["ansible.builtin.async_status"]
    assert cleanup["mode"] == "cleanup"
    assert block["always"][0]["loop"] == ["{{ _claude_cli_security_job }}", "{{ _claude_cli_review_job }}"]


def test_limits_are_checked_before_any_failure_is_re_raised():
    tasks = _tasks("claude_cli_lens_jobs_check.yml")
    includes = [t for t in tasks if t.get("ansible.builtin.include_tasks") == "claude_cli_limit_stop.yml"]
    reraise = ["claude_cli_reraise" in t["vars"] for t in includes]
    assert reraise == [False, False, True, True]
