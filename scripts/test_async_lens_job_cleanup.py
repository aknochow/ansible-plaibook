"""Every async lens dispatch removes its ~/.ansible_async job files.

A job file holds the module's arguments (the prompts, with the diff under
review) and the model's findings. Each family's dispatches and wait sit in
one block whose always section includes remove_async_lens_jobs.yml, so the
files go after a success, a failed wait or a failed dispatch.
"""

from pathlib import Path

import jinja2
import pytest
import yaml

TASKS = Path(__file__).resolve().parent.parent / "roles" / "review" / "tasks"

# family file -> (job facts, async limit expression, a value to render it with)
FAMILIES = {
    "dispatch_lens_claude.yml": (["security_job", "review_job"], "600", {}),
    "dispatch_lens_gemini.yml": (["_gemini_security_job", "_gemini_review_job"], "600", {}),
    "dispatch_lens_openai.yml": (
        ["_openai_security_job", "_openai_review_job"],
        "{{ openai_lens_async_seconds }}",
        {"openai_lens_async_seconds": 660},
    ),
    "dispatch_lens_xai.yml": (
        ["_xai_security_job", "_xai_review_job", "_xai_security_retry_job", "_xai_review_retry_job"],
        "{{ (xai_timeout | float + 60) | int }}",
        {"xai_timeout": 600},
    ),
    "dispatch_lens_claude_cli.yml": (
        ["_claude_cli_security_job", "_claude_cli_review_job"],
        "{{ review_claude_cli_lens_async_seconds }}",
        {"review_claude_cli_lens_async_seconds": 960},
    ),
}


def _tasks(name: str) -> list:
    return yaml.safe_load((TASKS / name).read_text(encoding="utf-8"))


def _walk(tasks: list):
    for task in tasks:
        yield task
        for key in ("block", "rescue", "always"):
            yield from _walk(task.get(key) or [])


def _render(expr: str, **values: object) -> str:
    return jinja2.Environment().from_string(expr).render(**values).strip()


@pytest.mark.parametrize("name", sorted(FAMILIES))
def test_every_async_job_is_inside_the_block_that_removes_it(name):
    jobs, seconds, values = FAMILIES[name]
    tasks = _tasks(name)
    blocks = [t for t in tasks if "block" in t and "always" in t]
    assert len(blocks) == 1
    block = blocks[0]

    async_tasks = [t for t in _walk(tasks) if t.get("poll") == 0]
    inside = list(_walk(block["block"]))
    assert async_tasks and all(any(t is i for i in inside) for t in async_tasks)
    assert sorted(t["register"] for t in async_tasks) == sorted(jobs)

    # Every wait on these jobs is in the block too, so the files are removed
    # after the results are read.
    waits = [t for t in _walk(tasks) if "ansible.builtin.async_status" in t]
    assert waits and all(any(t is i for i in inside) for t in waits)

    # The always section collects and builds the normalized results
    # before removing the job files (so a wait failure cannot strand a
    # finished lens), so the cleanup include is the LAST entry, not the
    # only one.
    cleanup_tasks = [t for t in block["always"] if "ansible.builtin.include_tasks" in t]
    (cleanup,) = cleanup_tasks
    assert cleanup["ansible.builtin.include_tasks"] == "remove_async_lens_jobs.yml"
    assert block["always"][0] is cleanup
    # Cleanup runs FIRST (guaranteed removal of the async job files,
    # which hold prompts and the diff), then exactly the three guarded
    # set_facts -- collect, build Security, build Review -- so a wait
    # failure cannot strand a finished lens's results AND a build error
    # cannot skip the cleanup. This is what actually protects the
    # timeout fix. Other families keep only the cleanup include.
    always_set_facts = [t for t in block["always"] if "ansible.builtin.set_fact" in t]
    if name == "dispatch_lens_openai.yml":
        assert [t["name"] for t in always_set_facts] == [
            "OpenAI: collect both lens results",
            "OpenAI: build the normalized Security result",
            "OpenAI: build the normalized Review result",
        ]
        assert block["always"][0] is cleanup
        assert block["always"].index(always_set_facts[-1]) > block["always"].index(cleanup)
        assert all(t.get("when") == "_openai_lens_jobs.results is defined" for t in always_set_facts)
    else:
        assert not always_set_facts
    assert cleanup["vars"]["async_lens_jobs"] == [f"{{{{ {j} }}}}" for j in jobs]
    assert cleanup["vars"]["async_lens_job_seconds"] == seconds
    # The wait in the cleanup must cover each dispatch's own async limit.
    limits = {_render(str(t["async"]), **values) for t in async_tasks}
    assert limits == {_render(seconds, **values)}

    # The job facts are cleared first, so a job id from an earlier target
    # is never cleaned up again.
    reset = tasks[tasks.index(block) - 1]["ansible.builtin.set_fact"]
    assert reset == {j: {} for j in jobs}


def test_no_other_task_file_starts_an_async_job():
    starters = {
        path.name
        for path in TASKS.glob("*.yml")
        if any(t.get("poll") == 0 for t in _walk(yaml.safe_load(path.read_text(encoding="utf-8")) or []))
    }
    assert starters == set(FAMILIES)


def test_the_cleanup_waits_for_a_started_job_then_removes_it():
    settle, cleanup = _tasks("remove_async_lens_jobs.yml")
    # A running job writes its file when it ends, so the cleanup waits first.
    assert "mode" not in settle["ansible.builtin.async_status"]
    assert settle["loop"] == "{{ async_lens_jobs }}"
    assert settle["when"] == "item.ansible_job_id is defined"
    assert settle["until"] == "_async_lens_jobs_done.finished | default(true)"
    assert settle["failed_when"] is False
    retries = int(_render(settle["retries"], async_lens_job_seconds="960"))
    assert retries * settle["delay"] >= 960
    assert cleanup["ansible.builtin.async_status"]["mode"] == "cleanup"
    assert cleanup["loop"] == "{{ async_lens_jobs }}"
    assert cleanup["when"] == "item.ansible_job_id is defined"
    assert cleanup["failed_when"] is False
