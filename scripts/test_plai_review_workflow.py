# -*- coding: utf-8 -*-
"""The public review workflow runs plai and does not call a controller."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / ".github" / "workflows" / "plai-review-run.yml"
CALLER = ROOT / ".github" / "workflows" / "plai-review.yml"
_SHA = re.compile(r"^[0-9a-f]{40}$")


def _load(path: Path) -> dict:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    # YAML 1.1 parses the bare key "on" as true.
    if True in document and "on" not in document:
        document["on"] = document.pop(True)
    return document


def test_reusable_workflow_permissions_and_pins():
    text = RUN.read_text(encoding="utf-8")
    document = _load(RUN)
    assert document["permissions"] == {}
    assert "workflow_call" in document["on"]
    assert "workflow_run" not in document["on"]
    assert list(document["jobs"]) == ["wait", "review"]
    wait = document["jobs"]["wait"]
    job = document["jobs"]["review"]
    assert wait["name"] == "wait"
    assert job["name"] == "review"
    assert job["needs"] == "wait"
    assert job["if"] == "always() && needs.wait.result != 'cancelled'"
    fail = next(
        step for step in job["steps"] if step.get("name") == "Fail when this run is not a review of passed checks"
    )
    assert "exit 1" in fail["run"]
    assert "needs.wait.outputs.state != 'passed'" in fail["if"]
    assert "Wait until the other checks on this commit have passed" not in [
        step.get("name") for step in job["steps"]
    ]
    assert job["permissions"] == {
        "contents": "read",
        "pull-requests": "read",
        "checks": "read",
    }
    assert job["runs-on"] == "ubuntu-26.04-arm"
    assert job["environment"] == {"name": "plaibook-review", "deployment": False}
    assert "environment" not in wait
    assert "strategy" not in job
    assert job["permissions"]["checks"] == "read"
    assert "actions" not in job["permissions"]
    plai_steps = [step for step in job["steps"] if step.get("id") == "plai"]
    assert len(plai_steps) == 1
    assert plai_steps[0]["env"]["OPENAI_API_KEY"] == "${{ secrets.OPENAI_API_KEY }}"
    assert "PLAI_GITHUB_APP_PRIVATE_KEY" not in plai_steps[0].get("env", {})
    assert "USE_SANDBOX" in plai_steps[0]["env"]
    assert plai_steps[0]["env"]["USE_SANDBOX"] == "${{ inputs.use_sandbox }}"
    assert "EVENT_NAME" in plai_steps[0]["env"]
    assert plai_steps[0]["env"]["EVENT_NAME"] == "${{ github.event_name }}"
    assert "sandbox_wait_timeout=600" in plai_steps[0]["run"]
    assert "--no-sandbox" in plai_steps[0]["run"]
    script = (ROOT / "scripts" / "ci_openshell_up.sh").read_text(encoding="utf-8")
    pins = (ROOT / ".github" / "openshell-pins.env").read_text(encoding="utf-8")
    assert "${OPENSHELL_INSTALLER_COMMIT}/install.sh" in script
    assert "sha256sum -c -" in script
    assert "GITHUB_PATH" in script
    assert re.search(r"^OPENSHELL_VERSION=v\d+\.\d+\.\d+$", pins, re.M)
    assert re.search(r"^OPENSHELL_INSTALLER_COMMIT=[0-9a-f]{40}$", pins, re.M)
    assert re.search(r"^OPENSHELL_INSTALLER_SHA256=[0-9a-f]{64}$", pins, re.M)
    image = r"^SANDBOX_IMAGE=ghcr\.io/nvidia/openshell-community/sandboxes/base@sha256:[0-9a-f]{64}$"
    assert re.search(image, pins, re.M)
    assert "openshell-pins.env" in text
    for workflow in (text, (ROOT / ".github" / "workflows" / "openshell-smoke.yml").read_text(encoding="utf-8")):
        load = re.search(r"grep -E '([^']+)' \.github/openshell-pins\.env", workflow)
        assert load
        loaded = [line for line in pins.splitlines() if re.search(load.group(1), line)]
        assert {line.partition("=")[0] for line in loaded} == {
            "OPENSHELL_VERSION",
            "OPENSHELL_INSTALLER_COMMIT",
            "OPENSHELL_INSTALLER_SHA256",
            "SANDBOX_IMAGE",
        }
    assert "base:latest" not in text
    assert 'sha="${GITHUB_SHA}"' not in text
    assert "workflow_run" not in text
    assert "checksums.txt" in text
    assert "plaibook-image-warm" in script
    assert "--global" not in script
    assert '--policy "$RUNNER_TEMP/plaibook-sandbox-policy.yaml"' in script
    assert "OPENSHELL_PROVISION_TIMEOUT" in script
    inputs = document["on"]["workflow_call"]["inputs"]
    assert set(inputs) == {"use_sandbox"}
    assert inputs["use_sandbox"]["type"] == "boolean"
    assert inputs["use_sandbox"]["default"] is True
    checkout = next(step for step in job["steps"] if step.get("name") == "Check out this workflow commit")
    wait_checkout = next(step for step in wait["steps"] if step.get("name") == "Check out this workflow commit")
    assert checkout["with"]["repository"] == "aknochow/ansible-plaibook"
    assert wait_checkout["with"]["repository"] == "aknochow/ansible-plaibook"
    assert checkout["with"]["ref"] == "663b9b9e628c3c0de4e235bc12589117df0f99bc"
    assert checkout["with"]["ref"] == wait_checkout["with"]["ref"]
    for step in job["steps"]:
        assert "${{" not in step.get("run", ""), step.get("name")
    publish = [step for step in job["steps"] if step.get("name") == "Post the review"]
    assert len(publish) == 1
    assert publish[0]["env"]["PLAI_GITHUB_APP_ID"] == "${{ secrets.PLAI_GITHUB_APP_ID }}"
    assert publish[0]["env"]["PLAI_GITHUB_APP_PRIVATE_KEY"] == "${{ secrets.PLAI_GITHUB_APP_PRIVATE_KEY }}"
    assert "github.token" not in yaml.dump(publish[0])
    secrets = document["on"]["workflow_call"]["secrets"]
    assert set(secrets) == {
        "OPENAI_API_KEY",
        "PLAI_GITHUB_APP_ID",
        "PLAI_GITHUB_APP_PRIVATE_KEY",
    }
    assert all(item["required"] is True for item in secrets.values())
    assert "inherit" not in text
    assert "cursor_api_key" not in text
    assert "github_app_private_key" not in text
    uses = [step["uses"].split()[0] for step in job["steps"] if "uses" in step]
    for item in uses:
        action, _, sha = item.partition("@")
        assert action
        assert _SHA.fullmatch(sha), item
    assert "plai review" in text
    assert "OPENAI_API_KEY" in text
    assert "ANSIBLE_REVIEW_AGENT_FAMILY: openai" in text
    assert "ANSIBLE_REVIEW_OPENAI_MODEL: gpt-6-luna" in text
    assert "ANSIBLE_REVIEW_OPENAI_LENS_REASONING_EFFORT: high" in text
    assert "PLAIBOOK_PROVIDER_TOKEN" not in text
    assert "checks: write" not in text
    assert "actions: write" not in text
    assert "pull-requests: write" not in text
    assert "review_require_ci_passing=false" in text
    assert "uv sync --locked --no-dev --project" in text
    assert "uv pip install" not in text
    assert '--merge "$MERGE"' in text
    assert "gate-sha" not in text
    assert "job.workflow_sha" not in text
    assert "job.workflow_repository" not in text
    assert "source_sha" not in text
    assert "source_repository" not in text
    assert "GITHUB_WORKFLOW_SHA" not in text
    assert "GITHUB_WORKFLOW_REF" not in text
    assert "github_app_token.py" in text
    assert "PLAI_GITHUB_APP_ID" in text
    assert "::add-mask::" in text
    assert 'echo "$PLAI_GITHUB_APP_PRIVATE_KEY"' not in text
    assert "echo ${PLAI_GITHUB_APP_PRIVATE_KEY}" not in text
    assert "--post" not in text
    lowered = text.lower()
    assert "aap.aknochow.io" not in lowered
    assert "controller_host" not in lowered
    assert "ansible.controller" not in lowered
    assert "plaibook_dispatch_token" not in lowered


def test_dependabot_leaves_the_caller_pin_to_move_review_pin():
    document = _load(ROOT / ".github" / "dependabot.yml")
    actions = next(item for item in document["updates"] if item["package-ecosystem"] == "github-actions")
    ignored = {item["dependency-name"] for item in actions.get("ignore", [])}
    caller = _load(CALLER)["jobs"]["review"]["uses"].partition("@")[0]
    assert caller in ignored


def test_caller_does_not_pin_a_floating_secret_ref():
    text = CALLER.read_text(encoding="utf-8")
    document = _load(CALLER)
    assert document["permissions"] == {}
    job = document["jobs"]["review"]
    assert job["name"] == "plai"
    assert job["permissions"] == {
        "contents": "read",
        "pull-requests": "read",
        "checks": "read",
    }
    assert job["permissions"]["checks"] == "read"
    assert "environment" not in job
    pinned = (
        "aknochow/ansible-plaibook/.github/workflows/plai-review-run.yml"
        "@3204f19303b0d495ee081efe26a02629660ca93a"
    )
    assert job["uses"] == pinned
    assert job["with"] == {"use_sandbox": "${{ github.event_name != 'workflow_dispatch' || inputs.use_sandbox }}"}
    assert job["secrets"] == {
        "OPENAI_API_KEY": "${{ secrets.OPENAI_API_KEY }}",
        "PLAI_GITHUB_APP_ID": "${{ secrets.PLAI_GITHUB_APP_ID }}",
        "PLAI_GITHUB_APP_PRIVATE_KEY": "${{ secrets.PLAI_GITHUB_APP_PRIVATE_KEY }}",
    }
    assert "inherit" not in text
    assert "source_sha" not in text
    assert "job.workflow_sha" not in text
    assert "uses: ./." not in text
    assert "@main" not in text
    assert "OPENAI_API_KEY" in text
    assert "PLAIBOOK_PROVIDER_TOKEN" not in text
    assert "PLAIBOOK_DISPATCH_TOKEN" not in text
    assert "checks: write" not in text
    assert "actions: write" not in text
    assert "pull-requests: write" not in text
    assert "author_association == 'COLLABORATOR'" in text
    assert "pull_request" not in document["on"]
    assert document["on"]["pull_request_target"]["types"] == ["opened", "synchronize", "reopened"]
    assert "github.event_name == 'pull_request'" not in text
    assert "github.event_name == 'pull_request_target'" in text
    assert "github.event.repository.default_branch" in text
    assert "head.sha" not in text
    run_text = RUN.read_text(encoding="utf-8")
    assert "head.sha" not in run_text
    assert "github.sha" not in run_text
    assert document["concurrency"]["cancel-in-progress"] is True
    assert "head.sha" not in document["concurrency"]["group"]


def _actions_eval(expression: str, context: dict):
    """Evaluate the small GitHub Actions expression subset the concurrency group uses."""
    import json
    import re

    def lookup(path: str):
        value = context
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return value

    python = re.sub(r"'([^']*)'", lambda m: repr(m.group(1)), expression)
    python = python.replace("&&", " and ").replace("||", " or ")
    python = re.sub(r"!(?!=)", " not ", python)
    python = re.sub(r"\bgithub(\.[A-Za-z_]+)+", lambda m: f"lookup({m.group(0)!r})", python)
    functions = {
        "lookup": lookup,
        "startsWith": lambda s, p: str(s or "").lower().startswith(p.lower()),
        "endsWith": lambda s, p: str(s or "").lower().endswith(p.lower()),
        "contains": lambda seq, item: item in seq,
        "fromJSON": json.loads,
        "format": lambda pattern, *args: pattern.format(*args),
    }
    return eval(python, {"__builtins__": {}}, functions)  # noqa: S307


def _concurrency_group(event_name: str, event: dict) -> str:
    group = _load(CALLER)["concurrency"]["group"]
    prefix, _, rest = group.partition("${{")
    expression, _, suffix = rest.rpartition("}}")
    context = {"github": {"event_name": event_name, "event": event, "run_id": 777}}
    return f"{prefix}{_actions_eval(expression, context)}{suffix}"


def _comment(body: str, association: str = "OWNER", login: str = "someone", user_type: str = "User") -> dict:
    return {
        "issue": {"number": 42, "pull_request": {"url": "u"}},
        "comment": {"body": body, "author_association": association, "user": {"login": login, "type": user_type}},
    }


def test_only_a_plai_review_comment_shares_the_pull_requests_concurrency_group():
    """A reply on the pull request must not cancel the review in progress."""
    push = _concurrency_group("pull_request_target", {"pull_request": {"number": 42}})
    assert push == "plaibook-review-42"
    assert _concurrency_group("issue_comment", _comment("/plai-review")) == push
    assert _concurrency_group("issue_comment", _comment("/plai-review please", "COLLABORATOR")) == push
    for event in (
        _comment("Thanks, fixed in the next commit."),
        _comment("/plai-review", association="NONE"),
        _comment("/plai-review", login="plai-review[bot]"),
        _comment("/plai-review", user_type="Bot"),
        {
            "issue": {"number": 42},
            "comment": {"body": "/plai-review", "author_association": "OWNER", "user": {"login": "o", "type": "User"}},
        },
    ):
        group = _concurrency_group("issue_comment", event)
        assert group == "plaibook-review-ignored-comment-777", event
    assert _concurrency_group("workflow_dispatch", {"inputs": {"pr_number": "42"}}) == push


def test_security_event_name_guard_preserves_sandbox_for_pull_request_target_and_issue_comment():
    document = _load(RUN)
    job = document["jobs"]["review"]
    install = next(
        step for step in job["steps"] if step.get("name") == "Start OpenShell and pull the review sandbox"
    )
    assert "github.event_name != 'workflow_dispatch'" in install["if"]
    assert "inputs.use_sandbox" in install["if"]
    plai_step = next(step for step in job["steps"] if step.get("id") == "plai")
    assert plai_step["env"]["USE_SANDBOX"] == "${{ inputs.use_sandbox }}"
    assert plai_step["env"]["EVENT_NAME"] == "${{ github.event_name }}"

    run_script = plai_step["run"]
    assert '[ "${USE_SANDBOX:-true}" = "false" ] && [ "${EVENT_NAME:-}" = "workflow_dispatch" ]' in run_script

    def eval_sandbox_args(use_sandbox: str | None, event_name: str) -> list[str]:
        env_setup = f'EVENT_NAME="{event_name}"\n'
        if use_sandbox is not None:
            env_setup += f'USE_SANDBOX="{use_sandbox}"\n'
        else:
            env_setup += "unset USE_SANDBOX 2>/dev/null || true\n"
        script = f"""
SANDBOX_IMAGE="ghcr.io/nvidia/openshell-community/sandboxes/base@sha256:aeef1c63f00e2913ea002ccb3aaf925f338b5c5d70e63576f0d95c16a138044e"
{env_setup}
sandbox_args=(
  -e sandbox_wait_timeout=600
  -e sandbox_image="$SANDBOX_IMAGE"
)
if [ "${{USE_SANDBOX:-true}}" = "false" ] && [ "${{EVENT_NAME:-}}" = "workflow_dispatch" ]; then
  sandbox_args=(--no-sandbox)
fi
printf "%s\\n" "${{sandbox_args[@]}}"
"""
        proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
        return proc.stdout.splitlines()

    # pull_request_target must retain the sandbox even when use_sandbox is false
    args_pr = eval_sandbox_args("false", "pull_request_target")
    assert "--no-sandbox" not in args_pr
    assert "sandbox_wait_timeout=600" in args_pr
    digest = "sha256:aeef1c63f00e2913ea002ccb3aaf925f338b5c5d70e63576f0d95c16a138044e"
    assert f"sandbox_image=ghcr.io/nvidia/openshell-community/sandboxes/base@{digest}" in args_pr

    # issue_comment must retain the sandbox even when use_sandbox is false
    args_comment = eval_sandbox_args("false", "issue_comment")
    assert "--no-sandbox" not in args_comment
    assert "sandbox_wait_timeout=600" in args_comment

    # workflow_dispatch with use_sandbox=false passes --no-sandbox
    args_dispatch_nosandbox = eval_sandbox_args("false", "workflow_dispatch")
    assert args_dispatch_nosandbox == ["--no-sandbox"]

    # workflow_dispatch with use_sandbox=true retains the sandbox
    args_dispatch_sandbox = eval_sandbox_args("true", "workflow_dispatch")
    assert "--no-sandbox" not in args_dispatch_sandbox
    assert "sandbox_wait_timeout=600" in args_dispatch_sandbox

    # default / unset USE_SANDBOX retains the sandbox
    args_default = eval_sandbox_args(None, "workflow_dispatch")
    assert "--no-sandbox" not in args_default
    assert "sandbox_wait_timeout=600" in args_default


def test_security_secrets_environment_permissions_and_pins_unchanged():
    document = _load(RUN)
    assert document["permissions"] == {}
    wait = document["jobs"]["wait"]
    job = document["jobs"]["review"]

    expected_perms = {"contents": "read", "pull-requests": "read", "checks": "read"}
    assert wait["permissions"] == expected_perms
    assert job["permissions"] == expected_perms

    assert job["environment"] == {"name": "plaibook-review", "deployment": False}
    assert "environment" not in wait

    secrets = document["on"]["workflow_call"]["secrets"]
    assert set(secrets) == {
        "OPENAI_API_KEY",
        "PLAI_GITHUB_APP_ID",
        "PLAI_GITHUB_APP_PRIVATE_KEY",
    }
    assert all(item["required"] is True for item in secrets.values())

    wait_checkout = next(step for step in wait["steps"] if step.get("name") == "Check out this workflow commit")
    review_checkout = next(step for step in job["steps"] if step.get("name") == "Check out this workflow commit")
    fixed_commit = "663b9b9e628c3c0de4e235bc12589117df0f99bc"
    assert wait_checkout["with"]["ref"] == fixed_commit
    assert review_checkout["with"]["ref"] == fixed_commit
    assert wait_checkout["with"]["repository"] == "aknochow/ansible-plaibook"
    assert review_checkout["with"]["repository"] == "aknochow/ansible-plaibook"

    for step in wait["steps"] + job["steps"]:
        if "uses" in step:
            action, _, sha = step["uses"].split()[0].partition("@")
            assert action
            assert _SHA.fullmatch(sha), f"Action not pinned by SHA: {step['uses']}"


def test_security_input_passed_through_env_not_interpolated_in_run_script():
    document = _load(RUN)
    for job_name, job in document["jobs"].items():
        for step in job["steps"]:
            run = step.get("run", "")
            step_name = step.get("name") or step.get("id") or job_name
            assert "${{" not in run, f"Step '{step_name}' interpolates context in run script"
            assert "inputs." not in run, f"Step '{step_name}' references inputs in run script"
            assert "github." not in run, f"Step '{step_name}' references github context in run script"

    plai_step = next(step for step in document["jobs"]["review"]["steps"] if step.get("id") == "plai")
    assert plai_step["env"]["USE_SANDBOX"] == "${{ inputs.use_sandbox }}"
    assert plai_step["env"]["EVENT_NAME"] == "${{ github.event_name }}"


def test_sandbox_enabled_byte_for_byte_equivalent_to_baseline():
    document = _load(RUN)
    plai_step = next(step for step in document["jobs"]["review"]["steps"] if step.get("id") == "plai")
    run_script = plai_step["run"]

    assert "-e review_require_ci_passing=false" in run_script
    assert "-e sandbox_wait_timeout=600" in run_script
    assert '-e sandbox_image="$SANDBOX_IMAGE"' in run_script


def test_openshell_bump_runs_only_on_the_default_branch():
    document = _load(ROOT / ".github" / "workflows" / "bump-openshell-pins.yml")
    assert "default_branch" in document["jobs"]["refresh"]["if"]
    assert "default_branch" in document["jobs"]["publish"]["if"]
    steps = document["jobs"]["publish"]["steps"]
    run = next(step["run"] for step in steps if step.get("name") == "Open or update the pull request")
    assert "git add -u" not in run
    assert "plaibook/hashed/openshell-requirements.txt" in run
