"""Every aknochow.claude.agent call stays inside the checkout and the login's model access.

Measured with the SDK's default permission mode: Read, Grep and Glob are
refused outside ``cwd``, including through a symlink inside it. The
login's claude.ai connectors still join a session that runs for more
than a turn unless ENABLE_CLAUDEAI_MCP_SERVERS is false.
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "roles" / "review" / "tasks"
READ_ONLY_TOOLS = {"Read", "Grep", "Glob"}
# Every argument a review call may pass. Anything else (permission_mode,
# add_dirs, settings, allowed_tools, mcp_servers, ...) could widen the
# session, so a new one has to be added here on purpose. ``tools`` is
# required, so no call depends on the module's default tool set.
ALLOWED_ARGS = {
    "prompt", "system_prompt", "model", "effort", "output_format",
    "max_turns", "timeout", "setting_sources", "cwd", "tools",
}


def _tasks(node):
    if isinstance(node, list):
        for item in node:
            yield from _tasks(item)
    elif isinstance(node, dict):
        yield node
        for key in ("block", "rescue", "always"):
            if key in node:
                yield from _tasks(node[key])


def _agent_args(task):
    """Module arguments of an agent call, or None. Verify calls it through ``action:``."""
    if "aknochow.claude.agent" in task:
        return task["aknochow.claude.agent"]
    action = task.get("action")
    if isinstance(action, dict) and "_claude_cli_verify_module" in str(action.get("module")):
        return {key: value for key, value in action.items() if key != "module"}
    return None


def _agent_calls():
    calls = []
    for path in sorted(TASKS.glob("*.yml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        for task in _tasks(doc):
            args = _agent_args(task)
            if args is not None:
                calls.append((path.name, task, args))
    return calls


def test_agent_calls_are_found():
    names = {name for name, _task, _args in _agent_calls()}
    assert {
        "dispatch_lens_claude_cli.yml",
        "dispatch_explore_turn_attempt_claude_cli.yml",
        "dispatch_verify_turn_attempt_claude_cli.yml",
        "verify_continuity_audit_claude_cli.yml",
    } <= names


def test_agent_calls_clear_the_api_key_and_the_claude_ai_connectors():
    for name, task, _args in _agent_calls():
        env = task.get("environment")
        assert isinstance(env, dict), name
        assert env.get("ANTHROPIC_API_KEY") == "", name
        assert env.get("ENABLE_CLAUDEAI_MCP_SERVERS") == "false", name


def test_agent_calls_run_in_the_checkout_under_review():
    # An inherited working directory with Claude Code project config can
    # stall the SDK handshake; every call names the checkout instead.
    for name, _task, args in _agent_calls():
        assert args.get("cwd") == "{{ review_claude_cli_cwd }}", name


def test_agent_calls_keep_read_only_tools_and_the_default_permission_scope():
    for name, _task, args in _agent_calls():
        assert set(args) <= ALLOWED_ARGS, (name, sorted(set(args) - ALLOWED_ARGS))
        assert args.get("setting_sources") == "{{ review_claude_cli_setting_sources }}", name
        assert "tools" in args, name
        assert isinstance(args["tools"], list), name
        assert set(args["tools"]) <= READ_ONLY_TOOLS, name


def test_no_settings_source_loads_by_default():
    """user, project or local would load the reviewed checkout's or the host's .claude settings."""
    defaults = yaml.safe_load((ROOT / "roles" / "review" / "defaults" / "main.yml").read_text(encoding="utf-8"))
    assert defaults["review_claude_cli_setting_sources"] == []


def _set_facts(name):
    doc = yaml.safe_load((TASKS / name).read_text(encoding="utf-8")) or []
    return [task["ansible.builtin.set_fact"] for task in _tasks(doc) if "ansible.builtin.set_fact" in task]


def test_claude_cli_cwd_is_the_controller_checkout():
    """claude_cli runs on the controller, so a sandboxed run must not hand it
    the in-sandbox path (``/sandbox/...``) that review_repo_path names."""
    review_vars = yaml.safe_load((ROOT / "roles" / "review" / "vars" / "main.yml").read_text(encoding="utf-8"))
    assert review_vars["review_claude_cli_cwd"] == (
        "{{ review_controller_repo_path | default(review_repo_path) }}"
    )
    pr_outputs = [facts for facts in _set_facts("resolve_target_pr.yml") if "review_repo_path" in facts]
    assert pr_outputs, "resolve_target_pr.yml no longer sets review_repo_path"
    for facts in pr_outputs:
        assert facts.get("review_controller_repo_path") == "{{ review_clone_dir_controller.path }}"
    for facts in _set_facts("resolve_commit_refs.yml"):
        if "review_repo_path" in facts:
            assert facts.get("review_controller_repo_path") == "{{ repo_path }}"
    branch = [facts for facts in _set_facts("resolve_target_branch.yml") if "review_repo_path" in facts]
    assert branch and all("review_delegate_host" in facts.get("review_controller_repo_path", "") for facts in branch)
