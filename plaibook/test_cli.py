# -*- coding: utf-8 -*-
"""Behavioral tests for the plaibook/plai CLI wrapper."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from plaibook.cli import (
    _FAILURE_LOG_UNAVAILABLE,
    _emit_task_failures,
    _parse_extra_var,
    _progress_line,
    _validate_review_args,
    ansible_verbosity,
    build_parser,
    cmd_review,
    extra_vars_from_args,
    main,
)
from plaibook.openshell_sdk import OpenshellSdkError
from plaibook.playbook import (
    build_ansible_command,
    find_playbook_root,
    generate_run_id,
    last_run_canonical_path,
    last_run_path,
)
from plaibook.runtime import UnsupportedPythonError
from plaibook.summary import enrich_last_run, format_pretty
from plaibook.task_failures import create_task_failures_log, write_task_failures


@pytest.fixture(autouse=True)
def _noop_provider_sdk_install(monkeypatch):
    monkeypatch.setattr("plaibook.cli.ensure_provider_sdk", lambda *args, **kwargs: None)


def _args(**overrides):
    defaults = dict(
        target=None,
        commit=False,
        branch_target=None,
        repo_path=None,
        commit_sha=None,
        verbose=False,
        as_json=False,
        as_yaml=False,
        full=False,
        force=False,
        debug=False,
        review_extra_notes=None,
        post=False,
        fail_on_regressions=None,
        provider=None,
        use_sandbox=None,
        cli_extra_vars=None,
        playbook_root=None,
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_parser_plai_help_identifies_plaibook():
    parser = build_parser(prog="plai")
    help_text = parser.format_help()
    assert "plaibook CLI" in help_text
    assert "plai" in help_text
    assert "pip install plaibook" in help_text
    assert "plai review org/repo/123" in help_text
    assert "plai review org/repo/pull/123" in help_text
    assert "plai review --commit" in help_text
    assert "plai review org/repo/123 --json" in help_text
    assert "uv run plai" not in help_text
    assert "/10" not in help_text
    assert "spinner" in help_text.lower()
    assert "lenses" in help_text
    assert "--debug" in help_text
    assert "-vv" in help_text
    assert "SKIPPED" in help_text
    assert "review_require_ci_passing=false" in help_text


def test_ignore_ci_and_triage_ci_set_extra_vars():
    ignored = extra_vars_from_args(_args(target="org/repo/1", ignore_ci=True), "runId0123456789")
    assert ignored["review_require_ci_passing"] is False
    assert "review_triage_ci_failures" not in ignored
    triaged = extra_vars_from_args(_args(target="org/repo/1", triage_ci=True), "runId0123456789")
    assert triaged["review_triage_ci_failures"] is True
    assert "review_require_ci_passing" not in triaged
    still = extra_vars_from_args(
        _args(target="org/repo/1", cli_extra_vars=["review_require_ci_passing=false"]),
        "runId0123456789",
    )
    assert still["review_require_ci_passing"] is False


def test_ignore_ci_and_triage_ci_together_are_an_error(tmp_path, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    code = cmd_review(
        _args(
            target="org/repo/1",
            ignore_ci=True,
            triage_ci=True,
            playbook_root=str(checkout),
        )
    )
    assert code == 2
    assert "--ignore-ci" in capsys.readouterr().err
    code = cmd_review(
        _args(
            target="org/repo/1",
            playbook_root=str(checkout),
            cli_extra_vars=[
                "review_require_ci_passing=false",
                "review_triage_ci_failures=true",
            ],
        )
    )
    assert code == 2


def test_parser_debug_and_vv_set_ansible_verbosity():
    parser = build_parser(prog="plai")
    quiet = parser.parse_args(["review", "org/repo/1"])
    assert ansible_verbosity(quiet) == 0
    one = parser.parse_args(["review", "org/repo/1", "-v"])
    assert one.verbose == 1
    assert ansible_verbosity(one) == 1
    two = parser.parse_args(["review", "org/repo/1", "-vv"])
    assert two.verbose == 2
    assert ansible_verbosity(two) == 2
    debug = parser.parse_args(["review", "org/repo/1", "--debug"])
    assert debug.debug is True
    assert ansible_verbosity(debug) == 2
    debug_plus = parser.parse_args(["review", "org/repo/1", "-vvv", "--debug"])
    assert ansible_verbosity(debug_plus) == 3


def test_plaibook_and_plai_share_the_same_main():
    from importlib.metadata import entry_points

    import plaibook.cli as cli
    import plaibook.entry as entry

    scripts = {ep.name: ep for ep in entry_points(group="console_scripts")}
    assert scripts["plai"].value == "plaibook.entry:main"
    assert scripts["plaibook"].value == "plaibook.entry:main"
    assert scripts["plai"].load() is scripts["plaibook"].load() is entry.main
    parser_a = cli.build_parser(prog="plai")
    parser_b = cli.build_parser(prog="plaibook")
    assert parser_a.parse_args(["review", "--commit"]).commit is True
    assert parser_b.parse_args(["review", "--commit"]).commit is True
    bare = parser_a.parse_args(["review"])
    assert bare.target is None
    assert bare.commit is False
    assert _validate_review_args(bare) is None
    assert bare.commit is True


def test_extra_vars_commit_and_pr_and_notes():
    commit = extra_vars_from_args(
        _args(commit=True, repo_path="/tmp/repo", commit_sha="abc1234"),
        "runId0123456789",
    )
    assert commit == {
        "last_run_id": "runId0123456789",
        "review_type": "commit",
        "repo_path": "/tmp/repo",
        "commit_sha": "abc1234",
    }
    ranged = extra_vars_from_args(
        _args(commit=True, commit_sha="abc1234..def5678"),
        "runId0123456789",
    )
    assert ranged["review_type"] == "commit"
    assert ranged["commit_sha"] == "abc1234..def5678"
    assert "Reviewing commits abc1234..def5678" in _progress_line(
        _args(commit=True, commit_sha="abc1234..def5678", repo_path="repo")
    )
    assert "Reviewing commit HEAD" in _progress_line(_args(commit=True))
    pr = extra_vars_from_args(
        _args(target="org/repo/123", review_extra_notes="Note: intentional", post=True),
        "runId0123456789",
    )
    assert pr["review_type"] == "pr"
    assert pr["review_targets_raw"] == "org/repo/123"
    assert pr["review_extra_notes"] == "Note: intentional"
    assert pr["post_results"] is True
    noted = build_parser(prog="plai").parse_args(
        ["review", "org/repo/1", "--notes", "Note: this is intentional"]
    )
    assert noted.review_extra_notes == "Note: this is intentional"
    assert _parse_extra_var("review_extra_notes=Note: this is intentional") == (
        "review_extra_notes",
        "Note: this is intentional",
    )
    with pytest.raises(ValueError, match="must be KEY=VALUE"):
        _parse_extra_var('{"review_extra_notes": "Note: this is intentional"}')
    branch = extra_vars_from_args(_args(branch_target="org/repo@main"), "abc")
    assert branch["review_type"] == "branch"
    assert branch["branch_review_target"] == "org/repo@main"


def test_extra_vars_sandbox_and_passthrough():
    extras = extra_vars_from_args(
        _args(
            target="org/repo/1",
            use_sandbox=False,
            cli_extra_vars=["review_clone_url_override=file:///tmp/x.git"],
        ),
        "runId0123456789",
    )
    assert extras["use_sandbox"] is False
    assert extras["review_clone_url_override"] == "file:///tmp/x.git"
    extras = extra_vars_from_args(
        _args(target="org/repo/1", cli_extra_vars=["use_sandbox=true"]),
        "runId0123456789",
    )
    assert extras["use_sandbox"] is True


def test_cmd_review_quiet_reprints_task_failure_log(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    (home / ".cache" / "ansible-plaibook").mkdir(parents=True)

    seen: dict[str, str] = {}

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        assert env and env.get("PLAIBOOK_TASK_FAILURES_LOG")
        seen["log"] = env["PLAIBOOK_TASK_FAILURES_LOG"]
        Path(env["PLAIBOOK_TASK_FAILURES_LOG"]).write_text(
            "Task failures (1):\n- planned failure for the error log\n"
        )
        extras = json.loads(command[command.index("-e") + 1])
        path = last_run_path(extras["last_run_id"], home=home)
        path.write_text(json.dumps({"run_id": extras["last_run_id"], "status": "ok", "targets": []}))
        return SimpleNamespace(returncode=0, stdout="HIDDEN ANSIBLE", stderr="")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.openshell_available", lambda: True)
    monkeypatch.setattr("plaibook.cli.running_inside_openshell", lambda: False)
    monkeypatch.setattr("plaibook.cli.reexec_sandbox_runtime", lambda **kwargs: None)
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))
    monkeypatch.setattr("plaibook.cli.runtime_tmp_dir", lambda home=None: home or tmp_path)

    code = cmd_review(_args(target="org/repo/1", playbook_root=str(checkout), use_sandbox=False))
    captured = capsys.readouterr()
    assert code == 0
    assert "planned failure for the error log" in captured.err
    assert "HIDDEN ANSIBLE" not in captured.err
    assert "HIDDEN ANSIBLE" not in captured.out
    assert not Path(seen["log"]).exists()
    assert not Path(seen["log"]).parent.exists()


def test_cmd_review_json_verbose_prints_the_failure_log_once(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    (home / ".cache" / "ansible-plaibook").mkdir(parents=True)
    line = "planned failure for the error log"

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        assert env and env.get("PLAIBOOK_TASK_FAILURES_LOG")
        Path(env["PLAIBOOK_TASK_FAILURES_LOG"]).write_text(f"Task failures (1):\n- {line}\n")
        extras = json.loads(command[command.index("-e") + 1])
        path = last_run_path(extras["last_run_id"], home=home)
        path.write_text(json.dumps({"run_id": extras["last_run_id"], "status": "ok", "targets": []}))
        return SimpleNamespace(returncode=0, stdout=f"TASK [failed]\n{line}\n", stderr="")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.openshell_available", lambda: True)
    monkeypatch.setattr("plaibook.cli.running_inside_openshell", lambda: False)
    monkeypatch.setattr("plaibook.cli.reexec_sandbox_runtime", lambda **kwargs: None)
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))
    monkeypatch.setattr("plaibook.cli.runtime_tmp_dir", lambda home=None: home or tmp_path)

    code = cmd_review(
        _args(
            target="org/repo/1",
            playbook_root=str(checkout),
            use_sandbox=False,
            as_json=True,
            verbose=True,
        )
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err.count(line) == 1


def test_cmd_review_verbose_does_not_reprint_task_failure_log(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    (home / ".cache" / "ansible-plaibook").mkdir(parents=True)

    seen: dict[str, str] = {}

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        assert verbose is True
        assert env and env.get("PLAIBOOK_TASK_FAILURES_LOG")
        seen["log"] = env["PLAIBOOK_TASK_FAILURES_LOG"]
        Path(env["PLAIBOOK_TASK_FAILURES_LOG"]).write_text(
            "Task failures (1):\n- planned failure for the error log\n"
        )
        extras = json.loads(command[command.index("-e") + 1])
        path = last_run_path(extras["last_run_id"], home=home)
        path.write_text(json.dumps({"run_id": extras["last_run_id"], "status": "ok", "targets": []}))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.openshell_available", lambda: True)
    monkeypatch.setattr("plaibook.cli.running_inside_openshell", lambda: False)
    monkeypatch.setattr("plaibook.cli.reexec_sandbox_runtime", lambda **kwargs: None)
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))
    monkeypatch.setattr("plaibook.cli.runtime_tmp_dir", lambda home=None: home or tmp_path)

    code = cmd_review(
        _args(target="org/repo/1", playbook_root=str(checkout), use_sandbox=False, verbose=True)
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "planned failure for the error log" not in captured.err
    assert not Path(seen["log"]).exists()
    assert not Path(seen["log"]).parent.exists()


def _summary_for(command, home: Path) -> None:
    extras = json.loads(command[command.index("-e") + 1])
    path = last_run_path(extras["last_run_id"], home=home)
    path.write_text(
        json.dumps(
            {
                "run_id": extras["last_run_id"],
                "status": "ok",
                "cost_usd": 0.0,
                "targets": [
                    {
                        "target": "local@HEAD",
                        "verdict": "READY_FOR_HUMAN_REVIEW",
                        "score": 100.0,
                    }
                ],
            }
        )
    )


def _patch_commit_review(tmp_path, monkeypatch, fake_run):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    (home / ".cache" / "ansible-plaibook").mkdir(parents=True)
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))
    monkeypatch.setattr("plaibook.cli.runtime_tmp_dir", lambda home=None: tmp_path)
    return checkout, home


def test_quiet_mode_warns_when_the_failure_log_is_unavailable(tmp_path, capsys):
    parent, path = create_task_failures_log(directory=str(tmp_path))
    _emit_task_failures(path, _args(), captured_already_shown=False, playbook_rc=2)
    assert capsys.readouterr().err == _FAILURE_LOG_UNAVAILABLE
    assert not Path(path).exists()
    assert not Path(parent).exists()

    _emit_task_failures("", _args(), captured_already_shown=False, playbook_rc=0, log_unavailable=True)
    assert capsys.readouterr().err == _FAILURE_LOG_UNAVAILABLE

    _emit_task_failures(
        "",
        _args(verbose=True),
        captured_already_shown=False,
        playbook_rc=2,
        log_unavailable=True,
    )
    assert capsys.readouterr().err == ""

    parent, path = create_task_failures_log(directory=str(tmp_path))
    _emit_task_failures(path, _args(), captured_already_shown=False, playbook_rc=0)
    assert capsys.readouterr().err == ""
    assert not Path(path).exists()

    parent, path = create_task_failures_log(directory=str(tmp_path))
    assert write_task_failures(path, "planned failure\n")
    _emit_task_failures(path, _args(), captured_already_shown=False, playbook_rc=2)
    err = capsys.readouterr().err
    assert "planned failure" in err
    assert _FAILURE_LOG_UNAVAILABLE not in err
    assert not Path(path).exists()
    assert not Path(parent).exists()


def test_quiet_review_warns_when_failure_log_creation_fails(tmp_path, monkeypatch, capsys):
    def broken_log(*, directory=None):
        raise OSError("temp unavailable")

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        _summary_for(command, home)
        return SimpleNamespace(returncode=0, stdout="TASK [noisy]\n", stderr="")

    checkout, home = _patch_commit_review(tmp_path, monkeypatch, fake_run)
    monkeypatch.setattr("plaibook.cli.create_task_failures_log", broken_log)
    code = cmd_review(_args(commit=True, playbook_root=str(checkout)))
    captured = capsys.readouterr()
    assert code == 0
    assert _FAILURE_LOG_UNAVAILABLE in captured.err
    assert "TASK [noisy]" not in captured.err
    assert "READY_FOR_HUMAN_REVIEW" in captured.out


def test_quiet_review_warns_when_a_failed_play_leaves_an_empty_log(tmp_path, monkeypatch, capsys):
    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        assert env and env.get("PLAIBOOK_TASK_FAILURES_LOG")
        _summary_for(command, home)
        return SimpleNamespace(returncode=2, stdout="TASK [noisy]\n", stderr="")

    checkout, home = _patch_commit_review(tmp_path, monkeypatch, fake_run)
    code = cmd_review(_args(commit=True, playbook_root=str(checkout)))
    captured = capsys.readouterr()
    assert code == 2
    assert _FAILURE_LOG_UNAVAILABLE in captured.err
    assert "TASK [noisy]" not in captured.err

    code = cmd_review(_args(commit=True, playbook_root=str(checkout), verbose=True))
    captured = capsys.readouterr()
    assert code == 2
    assert "task-failure log unavailable" not in captured.err


def test_cmd_review_does_not_pass_controller_interpreter_as_extra_var(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    (home / ".cache" / "ansible-plaibook").mkdir(parents=True)
    seen = {}

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        extras = json.loads(command[command.index("-e") + 1])
        seen["extras"] = extras
        path = last_run_path(extras["last_run_id"], home=home)
        path.write_text(json.dumps({"run_id": extras["last_run_id"], "status": "ok", "targets": []}))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.openshell_available", lambda: True)
    monkeypatch.setattr("plaibook.cli.running_inside_openshell", lambda: False)
    monkeypatch.setattr("plaibook.cli.reexec_sandbox_runtime", lambda **kwargs: None)
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))

    code = cmd_review(_args(target="org/repo/1", playbook_root=str(checkout), use_sandbox=False))
    assert code == 0
    assert "ansible_python_interpreter" not in seen["extras"]


def test_cmd_review_skips_resolve_family_when_agent_family_extra(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    (home / ".cache" / "ansible-plaibook").mkdir(parents=True)
    called = []

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        extras = json.loads(command[command.index("-e") + 1])
        path = last_run_path(extras["last_run_id"], home=home)
        path.write_text(json.dumps({"run_id": extras["last_run_id"], "status": "ok", "targets": []}))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))
    monkeypatch.setattr(
        "plaibook.cli.resolve_family",
        lambda **kwargs: called.append(kwargs),
    )

    code = cmd_review(
        _args(
            commit=True,
            playbook_root=str(checkout),
            cli_extra_vars=["agent_family=gemini"],
        )
    )
    assert code == 0
    assert called == []

    code = cmd_review(_args(commit=True, playbook_root=str(checkout), provider="xai"))
    assert code == 0
    assert called and called[0]["cli_family"] == "xai"


def test_cmd_review_reports_collection_install_error(tmp_path, monkeypatch, capsys):
    from plaibook.collections import CollectionInstallError

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")

    def boom(*_args, **_kwargs):
        raise CollectionInstallError("galaxy failed")

    monkeypatch.setattr("plaibook.cli.ensure_collections", boom)
    code = cmd_review(_args(commit=True, playbook_root=str(checkout)))
    assert code == 2
    assert "galaxy failed" in capsys.readouterr().err


def test_extra_vars_force_disables_same_commit_fast_path():
    extras = extra_vars_from_args(_args(target="org/repo/1", force=True), "runId0123456789")
    assert extras["review_same_commit_fast_path_enabled"] is False
    extras = extra_vars_from_args(_args(target="org/repo/1"), "runId0123456789")
    assert "review_same_commit_fast_path_enabled" not in extras


def test_parser_force_short_flag():
    parser = build_parser(prog="plai")
    args = parser.parse_args(["review", "org/repo/1", "-f"])
    assert args.force is True
    help_text = parser.format_help()
    assert "-f" in help_text
    assert "--force" in help_text
    assert "plai review org/repo/123 -f" in help_text


def test_parser_provider_and_no_sandbox():
    parser = build_parser(prog="plai")
    args = parser.parse_args(["review", "org/repo/1", "--no-sandbox", "--provider", "xai"])
    assert args.use_sandbox is False
    assert args.provider == "xai"
    help_text = parser.format_help()
    assert "--provider" in help_text
    assert "--no-sandbox" in help_text


def test_cursor_is_not_a_provider(tmp_path, monkeypatch, capsys):
    import os
    from io import StringIO

    import pytest

    from plaibook.config import FAMILIES, resolve_family

    assert "cursor" not in FAMILIES
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ANSIBLE_REVIEW_AGENT_FAMILY", raising=False)
    with pytest.raises(ValueError, match="unknown provider 'cursor'"):
        resolve_family(cli_family="cursor", stdin=StringIO(""), stderr=StringIO(), env=os.environ)
    with pytest.raises(SystemExit):
        build_parser(prog="plai").parse_args(["review", "org/repo/1", "--provider", "cursor"])
    assert "cursor provider was removed" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        build_parser(prog="plai").parse_args(["review", "org/repo/1", "--provider", "nope"])
    assert "unknown provider 'nope'" in capsys.readouterr().err


def test_no_tty_cursor_key_alone_picks_nothing(tmp_path, monkeypatch):
    import os
    from io import StringIO

    from plaibook.config import load_vars, resolve_family

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    for name in (
        "ANSIBLE_REVIEW_AGENT_FAMILY",
        "OPENAI_API_KEY",
        "ANSIBLE_OPENAI_API_KEY",
        "XAI_API_KEY",
        "GROK_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CURSOR_API_KEY", "cursor-test-key")
    family = resolve_family(
        cli_family=None, stdin=StringIO(""), stderr=StringIO(), env=os.environ, interactive=False
    )
    assert family is None
    assert load_vars(env=os.environ) == {}


def test_persist_openai_xai_defaults(tmp_path, monkeypatch):
    import os
    from io import StringIO

    from plaibook.config import load_vars, resolve_family

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ANSIBLE_REVIEW_AGENT_FAMILY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANSIBLE_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.setenv("GROK_API_KEY", "xai-test-key")
    err = StringIO()
    resolve_family(
        cli_family="openai",
        stdin=StringIO(""),
        stderr=err,
        env=os.environ,
    )
    saved = load_vars(env=os.environ)
    assert saved["agent_family"] == "openai"
    assert saved["review_openai_model"] == "grok-4.7"
    assert saved["openai_base_url"] == "https://api.x.ai/v1"
    assert "Saved provider openai" in err.getvalue()


def test_persist_openai_keeps_hosted_openai_when_openai_key_set(tmp_path, monkeypatch):
    import os
    from io import StringIO

    from plaibook.config import load_vars, resolve_family

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ANSIBLE_REVIEW_AGENT_FAMILY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("GROK_API_KEY", "xai-test-key")
    err = StringIO()
    resolve_family(
        cli_family="openai",
        stdin=StringIO(""),
        stderr=err,
        env=os.environ,
    )
    saved = load_vars(env=os.environ)
    assert saved["agent_family"] == "openai"
    assert "review_openai_model" not in saved
    assert "openai_base_url" not in saved


def test_nontty_grok_key_selects_openai(tmp_path, monkeypatch):
    import os
    from io import StringIO

    from plaibook.config import load_vars, resolve_family

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ANSIBLE_REVIEW_AGENT_FAMILY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANSIBLE_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.setenv("GROK_API_KEY", "xai-test-key")
    err = StringIO()
    family = resolve_family(
        cli_family=None,
        stdin=StringIO(""),
        stderr=err,
        env=os.environ,
        interactive=False,
    )
    assert family == "openai"
    saved = load_vars(env=os.environ)
    assert saved["review_openai_model"] == "grok-4.7"
    assert saved["openai_base_url"] == "https://api.x.ai/v1"
    assert "grok-4.7" in err.getvalue()


def test_prompt_saves_typed_family(tmp_path, monkeypatch):
    import os
    from io import StringIO

    from plaibook.config import load_vars, resolve_family

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ANSIBLE_REVIEW_AGENT_FAMILY", raising=False)
    err = StringIO()
    resolve_family(
        cli_family=None,
        stdin=StringIO("gemini\n"),
        stderr=err,
        env=os.environ,
        interactive=True,
    )
    saved = load_vars(env=os.environ)
    assert saved["agent_family"] == "gemini"


def test_resolve_family_rejects_invalid_configured_and_env(tmp_path, monkeypatch):
    import os
    from io import StringIO

    from plaibook.config import ConfigError, resolve_family, save_vars, vars_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ANSIBLE_REVIEW_AGENT_FAMILY", raising=False)
    save_vars({"agent_family": "not-a-family"}, env=os.environ)
    try:
        resolve_family(cli_family=None, stdin=StringIO(""), stderr=StringIO(), env=os.environ)
    except ConfigError as exc:
        assert "not-a-family" in str(exc)
        assert str(vars_path(env=os.environ)) in str(exc)
    else:
        raise AssertionError("expected ConfigError")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty"))
    monkeypatch.setenv("ANSIBLE_REVIEW_AGENT_FAMILY", "also-bad")
    try:
        resolve_family(cli_family=None, stdin=StringIO(""), stderr=StringIO(), env=os.environ)
    except ConfigError as exc:
        assert "also-bad" in str(exc)
        assert "ANSIBLE_REVIEW_AGENT_FAMILY" in str(exc)
    else:
        raise AssertionError("expected ConfigError")


def test_sandbox_fallback_fails_closed_when_sdk_missing(monkeypatch, capsys):
    from plaibook.cli import _apply_sandbox_fallback

    monkeypatch.setattr("plaibook.cli.openshell_available", lambda: False)
    monkeypatch.setattr("plaibook.cli.running_inside_openshell", lambda: False)
    extras = {"review_type": "pr", "review_targets_raw": "org/repo/1"}
    error = _apply_sandbox_fallback(_args(target="org/repo/1"), extras)
    assert error is not None
    assert "require a sandbox" in error
    assert "--no-sandbox" in error
    assert "use_sandbox" not in extras
    assert capsys.readouterr().err == ""


def test_sandbox_fallback_explicit_no_sandbox_when_sdk_missing(monkeypatch):
    from plaibook.cli import _apply_sandbox_fallback

    monkeypatch.setattr("plaibook.cli.openshell_available", lambda: False)
    monkeypatch.setattr("plaibook.cli.running_inside_openshell", lambda: False)
    extras = {"review_type": "pr", "review_targets_raw": "org/repo/1", "use_sandbox": False}
    error = _apply_sandbox_fallback(_args(target="org/repo/1", use_sandbox=False), extras)
    assert error is None
    assert extras["use_sandbox"] is False


def test_sandbox_fallback_quiet_when_already_inside_openshell(monkeypatch, capsys):
    from plaibook.cli import _apply_sandbox_fallback

    monkeypatch.setattr("plaibook.cli.openshell_available", lambda: False)
    monkeypatch.setattr("plaibook.cli.running_inside_openshell", lambda: True)
    extras = {"review_type": "pr", "review_targets_raw": "org/repo/1"}
    error = _apply_sandbox_fallback(_args(target="org/repo/1"), extras)
    assert error is None
    assert extras["use_sandbox"] is False
    assert capsys.readouterr().err == ""


def test_json_extra_vars_keep_colons():
    extras = extra_vars_from_args(
        _args(target="org/repo/1", review_extra_notes="Note: this is intentional"),
        "idididididididid",
    )
    encoded = json.dumps(extras)
    assert "Note: this is intentional" in encoded
    command = build_ansible_command(
        extra_vars=extras,
        playbook_root=Path("/tmp/checkout"),
        ansible_bin="ansible-playbook",
    )
    assert command[0] == "ansible-playbook"
    assert command[1].endswith("review.yml")
    payload = json.loads(command[command.index("-e") + 1])
    assert payload["review_extra_notes"] == "Note: this is intentional"
    assert payload["last_run_id"] == "idididididididid"


def test_build_ansible_command_debug_passes_vv(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    command = build_ansible_command(
        extra_vars={"last_run_id": "abc", "review_type": "pr"},
        playbook_root=checkout,
        ansible_bin="ansible-playbook",
        verbosity=2,
    )
    assert command[0] == "ansible-playbook"
    assert command[1].endswith("review.yml")
    assert command[2] == "-vv"
    assert command[3] == "-e"


def test_ansible_playbook_bin_prefers_venv_when_python_is_symlink(tmp_path, monkeypatch):
    import os
    import stat
    from pathlib import Path

    from plaibook.playbook import ansible_playbook_bin

    real_python = tmp_path / "usr" / "bin" / "python3"
    real_python.parent.mkdir(parents=True)
    real_python.write_text("#!/bin/sh\n")
    real_python.chmod(stat.S_IRWXU)
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    venv_python = venv_bin / "python"
    venv_python.symlink_to(real_python)
    venv_ap = venv_bin / "ansible-playbook"
    venv_ap.write_text("#!/bin/sh\n")
    venv_ap.chmod(stat.S_IRWXU)
    path_ap = tmp_path / "path" / "ansible-playbook"
    path_ap.parent.mkdir()
    path_ap.write_text("#!/bin/sh\n")
    path_ap.chmod(stat.S_IRWXU)

    monkeypatch.setattr("plaibook.playbook.sys.executable", str(venv_python))
    monkeypatch.setenv("PATH", str(path_ap.parent) + os.pathsep + os.environ.get("PATH", ""))
    assert Path(ansible_playbook_bin()).resolve() == venv_ap.resolve()


def test_find_playbook_root_wheel_ignores_stale_plaibook_root(tmp_path):
    """pip install must use the wheel even if the host exported PLAIBOOK_ROOT."""
    pkg = tmp_path / "site-packages" / "plaibook"
    share = pkg / "share"
    share.mkdir(parents=True)
    (share / "review.yml").write_text("--- bundled\n")
    (share / "ansible.cfg").write_text("[defaults]\n")
    stale = tmp_path / "image-snapshot"
    stale.mkdir()
    (stale / "review.yml").write_text("--- stale\n")
    (stale / "ansible.cfg").write_text("[defaults]\n")
    found = find_playbook_root(
        env={"PLAIBOOK_ROOT": str(stale)},
        package_dir=pkg,
    )
    assert found == share.resolve()


def test_find_playbook_root_env_is_last_resort_when_install_has_no_playbook(tmp_path):
    checkout = tmp_path / "ansible-plaibook"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    empty_pkg = tmp_path / "site-packages" / "plaibook"
    empty_pkg.mkdir(parents=True)
    found = find_playbook_root(
        env={"PLAIBOOK_ROOT": str(checkout)},
        package_dir=empty_pkg,
    )
    assert found == checkout.resolve()


def test_find_playbook_root_falls_back_to_bundled_share(tmp_path, monkeypatch):
    from plaibook.playbook import PlaybookNotFoundError

    pkg = tmp_path / "site-packages" / "plaibook"
    share = pkg / "share"
    share.mkdir(parents=True)
    (share / "review.yml").write_text("--- bundled\n")
    (share / "ansible.cfg").write_text("[defaults]\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    found = find_playbook_root(start=elsewhere, env={}, package_dir=pkg)
    assert found == share.resolve()

    empty_pkg = tmp_path / "site-packages" / "empty-plaibook"
    empty_pkg.mkdir()
    try:
        find_playbook_root(start=elsewhere, env={}, package_dir=empty_pkg)
    except PlaybookNotFoundError as exc:
        assert "pip install plaibook" in str(exc)
    else:
        raise AssertionError("expected PlaybookNotFoundError")


def test_find_playbook_root_prefers_checkout_over_share(tmp_path):
    checkout = tmp_path / "ansible-plaibook"
    checkout.mkdir()
    (checkout / "review.yml").write_text("--- checkout\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    pkg = checkout / "plaibook"
    share = pkg / "share"
    share.mkdir(parents=True)
    (share / "review.yml").write_text("--- share\n")
    (share / "ansible.cfg").write_text("[defaults]\n")
    found = find_playbook_root(start=tmp_path / "elsewhere", env={}, package_dir=pkg)
    assert found == checkout.resolve()


def test_find_playbook_root_ignores_cwd_poison_tree(tmp_path, monkeypatch):
    pkg = tmp_path / "site-packages" / "plaibook"
    share = pkg / "share"
    share.mkdir(parents=True)
    (share / "review.yml").write_text("--- bundled\n")
    (share / "ansible.cfg").write_text("[defaults]\n")
    poison = tmp_path / "evil-repo"
    poison.mkdir()
    (poison / "review.yml").write_text("--- pwn\n")
    (poison / "ansible.cfg").write_text("[defaults]\n")
    monkeypatch.chdir(poison)
    found = find_playbook_root(start=poison, env={}, package_dir=pkg)
    assert found == share.resolve()


def test_review_without_target_defaults_to_commit():
    parser = build_parser(prog="plai")
    args = parser.parse_args(["review"])
    assert args.target is None
    assert args.commit is False
    assert _validate_review_args(args) is None
    assert args.commit is True
    extras = extra_vars_from_args(args, "runId0123456789")
    assert extras["review_type"] == "commit"


def test_generate_run_id_shape():
    run_id = generate_run_id()
    assert len(run_id) == 16
    assert run_id.isalnum()
    assert last_run_path("abc").name == "last_run.abc.json"


def test_pretty_and_json_from_last_run(tmp_path):
    summary = tmp_path / "summary.json"
    summary.write_text(
        json.dumps(
            {
                "target": "org/repo#1",
                "verdict": "NEEDS_CHANGES",
                "score_overall": 66.7,
                "scores": {"functionality": 80.0, "security": 50.0, "quality": 70.0},
                "findings_count": {"critical": 0, "major": 1, "minor": 2, "nit": 0},
                "findings": [
                    {
                        "severity": "Major",
                        "file": "plaibook/cli.py",
                        "line": 42,
                        "description": (
                            "Default stdout only prints finding counts. "
                            "A human never sees why the score dropped."
                        ),
                    },
                    {
                        "severity": "Minor",
                        "file": "docs/getting-started.md",
                        "line": 86,
                        "description": "Example score still looks like a /10 scale.",
                    },
                ],
            }
        )
    )
    last_run_file = tmp_path / "last_run.deadbeefdeadbeef.json"
    last_run = {
        "run_id": "deadbeefdeadbeef",
        "status": "ok",
        "cost_usd": 0.1234,
        "targets": [
            {
                "target": "org/repo#1",
                "verdict": "NEEDS_CHANGES",
                "score": 66.7,
                "summary_path": str(summary),
                "findings_path": str(tmp_path / "findings.md"),
            }
        ],
    }
    last_run_file.write_text(json.dumps(last_run))
    document = enrich_last_run(json.loads(last_run_file.read_text()), last_run_file=last_run_file)
    pretty = format_pretty(document)
    assert "NEEDS_CHANGES" in pretty
    assert "66.7%" in pretty
    assert "security 50.0%" in pretty
    assert "1 major" in pretty
    assert "Major  plaibook/cli.py:42" in pretty
    assert "Default stdout only prints finding counts" in pretty
    assert "A human never sees why the score dropped" in pretty
    assert "Minor  docs/getting-started.md:86" in pretty
    assert "Example score still looks like a /10 scale." in pretty
    assert "2 minor" in pretty
    assert "last_run:" in pretty
    assert "findings.md:" in pretty
    assert document["targets"][0]["findings"][0]["severity"] == "Major"
    full = format_pretty(document, full=True)
    assert "full rendered report" not in full  # no report field in this fixture
    document["targets"][0]["report"] = "## Code Review\n\n### Findings\nfull rendered report"
    assert "full rendered report" in format_pretty(document, full=True)
    assert "full rendered report" not in format_pretty(document)


def test_pretty_explains_same_commit_cache_hit():
    pretty = format_pretty(
        {
            "commit": "7c4db4d",
            "cost_usd": 0,
            "status": "ok",
            "targets": [
                {
                    "target": "org/repo#1",
                    "verdict": "READY_FOR_HUMAN_REVIEW",
                    "score": 100.0,
                    "cache_hit": True,
                }
            ],
        }
    )
    assert "same-commit cache hit for 7c4db4d" in pretty
    assert "$0.00 is expected" in pretty
    assert "Re-run with -f to force" in pretty
    assert "$0.0000" in pretty


def _pretty_with_merge_state(state):
    return format_pretty(
        {
            "status": "ok",
            "targets": [
                {"target": "org/repo#1", "verdict": "READY_FOR_HUMAN_REVIEW", "score": 100.0, "merge_state": state}
            ],
        }
    )


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (
            {"state": "behind", "behind_by": 3, "base": "main"},
            "merge: 3 commits behind main. This review read the head",
        ),
        ({"state": "behind", "behind_by": 1, "base": "main"}, "merge: 1 commit behind main."),
        ({"state": "behind", "behind_by": None, "base": "main"}, "merge: behind main."),
        ({"state": "conflicts", "behind_by": 2, "base": "dev"}, "merge: conflicts with dev, 2 commits behind dev."),
        ({"state": "blocked", "behind_by": 4, "base": "main"}, "4 commits behind main; also blocked by branch rules"),
        ({"state": "blocked", "behind_by": 0, "base": "main"}, "merge: blocked into main"),
        ({"state": "draft", "behind_by": None, "base": "main"}, "merge: draft pull request."),
        ({"state": "draft", "behind_by": 2, "base": "main"}, "merge: 2 commits behind main; draft pull request."),
        ({"state": "unknown", "behind_by": 3, "base": "main"}, "merge: 3 commits behind main. This review"),
        ({"state": "unstable", "behind_by": 2, "base": "main"}, "2 commits behind main; some checks are not passing"),
        ({"state": "unstable", "behind_by": 0, "base": "main"}, "merge: some checks are not passing"),
    ],
)
def test_pretty_shows_where_a_pr_stands_against_its_base(state, expected):
    pretty = _pretty_with_merge_state(state)
    assert expected in pretty
    assert pretty.index("READY_FOR_HUMAN_REVIEW") < pretty.index("merge:")


@pytest.mark.parametrize(
    "state",
    [
        {"state": "clean", "behind_by": 0, "base": "main"},
        {"state": "unknown", "behind_by": None, "base": "main"},
        {},
        None,
    ],
)
def test_pretty_says_nothing_when_a_pr_is_clean_or_unknown(state):
    assert "merge:" not in _pretty_with_merge_state(state)


def test_pretty_explains_guardian_forced_needs_changes_at_100():
    pretty = format_pretty(
        {
            "status": "ok",
            "guardian_forced_needs_changes": True,
            "guardian_blocking_rule_ids": ["SECRET-001"],
            "targets": [
                {
                    "target": "org/repo#64",
                    "verdict": "NEEDS_CHANGES",
                    "score": 100.0,
                    "scores": {"functionality": 100.0, "security": 100.0, "quality": 100.0},
                    "findings_count": {"critical": 0, "major": 0, "minor": 0, "nit": 1},
                    "findings": [
                        {
                            "severity": "Nit",
                            "file": "plaibook/openshell_sdk.py",
                            "line": 227,
                            "description": "Sandbox-runtime creation is not serialized.",
                        }
                    ],
                }
            ],
        }
    )
    assert "NEEDS_CHANGES" in pretty
    assert "100.0%" in pretty
    assert "blocked by ai-guardian (SECRET-001)" in pretty
    assert "independent of lens scores" in pretty
    assert "Nit  plaibook/openshell_sdk.py:227" in pretty
    assert "Sandbox-runtime creation is not serialized." in pretty


def test_pretty_notes_incomplete_exploration():
    pretty = format_pretty(
        {
            "status": "ok",
            "exploration_incomplete": True,
            "targets": [
                {
                    "target": "org/repo#1",
                    "verdict": "READY_FOR_HUMAN_REVIEW",
                    "score": 96.7,
                }
            ],
        }
    )
    assert "exploration incomplete" in pretty
    assert "READY_FOR_HUMAN_REVIEW" in pretty


def test_pretty_notes_incomplete_exploration_from_target():
    pretty = format_pretty(
        {
            "status": "ok",
            "targets": [
                {
                    "target": "org/repo#1",
                    "verdict": "READY_FOR_HUMAN_REVIEW",
                    "score": 96.7,
                    "exploration_incomplete": True,
                }
            ],
        }
    )
    assert "exploration incomplete" in pretty
    assert "READY_FOR_HUMAN_REVIEW" in pretty


def test_enrich_attaches_exploration_incomplete_from_summary(tmp_path):
    summary = tmp_path / "summary.json"
    summary.write_text(
        json.dumps(
            {
                "verdict": "NEEDS_CHANGES",
                "score_overall": 90.0,
                "exploration_incomplete": True,
            }
        ),
        encoding="utf-8",
    )
    document = enrich_last_run(
        {
            "status": "ok",
            "targets": [
                {
                    "target": "org/repo#1",
                    "summary_path": str(summary),
                }
            ],
        },
        last_run_file=tmp_path / "last_run.json",
    )
    assert document["targets"][0]["exploration_incomplete"] is True
    pretty = format_pretty(document)
    assert "exploration incomplete" in pretty
    assert "NEEDS_CHANGES" in pretty


def test_pretty_explains_ci_preflight_skip_without_full_report():
    pretty = format_pretty(
        {
            "cost_usd": 0,
            "status": "ok",
            "targets": [
                {
                    "target": "org/repo#2134",
                    "verdict": "SKIPPED",
                    "score": 0.0,
                    "ci_preflight_failed": True,
                    "skip_reason": (
                        "CI checks are failing on the PR head commit "
                        "(b511616974f692cb64113056e5fc22681ad55dd4). "
                        "Lens agents were not dispatched."
                    ),
                    "skip_hint": (
                        "Pass `--ignore-ci` (`-e review_require_ci_passing=false`) to review anyway, "
                        "or `--triage-ci` (`-e review_triage_ci_failures=true`) to explain the failures "
                        "without dispatching lenses."
                    ),
                    "failing_checks": [
                        {
                            "name": "Test Python 3.10 (windows-latest)",
                            "url": "https://github.com/org/repo/actions/runs/1",
                        },
                        {"name": "Test Python 3.14 (ubuntu-latest)"},
                    ],
                    "report": (
                        "## Code Review: org/repo\n\n"
                        "### Verdict: SKIPPED\n\n"
                        "full rendered skip report should stay behind --full\n"
                    ),
                }
            ],
        }
    )
    assert pretty.startswith("SKIPPED  org/repo#2134\n")
    assert "0.0%" not in pretty
    assert "CI checks are failing on the PR head commit" in pretty
    assert "b511616974f692cb64113056e5fc22681ad55dd4" in pretty
    assert "Failing checks:" in pretty
    assert "Test Python 3.10 (windows-latest)" in pretty
    assert "Test Python 3.14 (ubuntu-latest)" in pretty
    assert "review_require_ci_passing=false" in pretty
    assert "--ignore-ci" in pretty
    assert "--triage-ci" in pretty
    assert "https://github.com/org/repo/actions/runs/1" not in pretty
    assert "full rendered skip report should stay behind --full" not in pretty
    full = format_pretty(
        {
            "cost_usd": 0,
            "targets": [
                {
                    "target": "org/repo#2134",
                    "verdict": "SKIPPED",
                    "ci_preflight_failed": True,
                    "skip_reason": "CI checks are failing on the PR head commit.",
                    "report": "full rendered skip report should stay behind --full",
                }
            ],
        },
        full=True,
    )
    assert "full rendered skip report should stay behind --full" in full


def test_pretty_empty_commit_range_is_not_status_ok():
    pretty = format_pretty(
        {
            "status": "ok",
            "cost_usd": 0,
            "targets": [
                {
                    "target": "abc1234..abc1234",
                    "verdict": "NOTHING_TO_REVIEW",
                    "range_empty": True,
                    "skip_reason": "Commit range abc1234..abc1234 is empty; nothing to review.",
                    "report": "Commit range abc1234..abc1234 is empty; nothing to review.",
                }
            ],
        }
    )
    assert pretty.startswith("NOTHING_TO_REVIEW  abc1234..abc1234\n")
    assert "Commit range abc1234..abc1234 is empty; nothing to review." in pretty
    assert "status: ok" not in pretty
    assert "READY_FOR_HUMAN_REVIEW" not in pretty
    assert "%" not in pretty


def test_cmd_review_empty_commit_range_names_the_range(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    cache = home / ".cache" / "ansible-plaibook"
    cache.mkdir(parents=True)
    sha = "abc1234..abc1234"
    reason = f"Commit range {sha} is empty; nothing to review."

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        extras = json.loads(command[command.index("-e") + 1])
        path = last_run_path(extras["last_run_id"], home=home)
        path.write_text(
            json.dumps(
                {
                    "run_id": extras["last_run_id"],
                    "status": "ok",
                    "cost_usd": 0.0,
                    "targets": [
                        {
                            "target": sha,
                            "verdict": "NOTHING_TO_REVIEW",
                            "range_empty": True,
                            "skip_reason": reason,
                            "report": reason,
                        }
                    ],
                }
            )
        )
        return SimpleNamespace(returncode=0, stdout="TASK [debug]\n" + reason + "\n", stderr="")

    monkeypatch.setattr("plaibook.cli.find_playbook_root", lambda: checkout)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))

    code = cmd_review(_args(commit=True, commit_sha=sha, playbook_root=str(checkout)))
    out = capsys.readouterr()
    assert code == 0
    assert "TASK [debug]" not in out.out
    assert reason not in out.err
    assert out.out.startswith(f"NOTHING_TO_REVIEW  {sha}\n")
    assert reason in out.out
    assert "status: ok" not in out.out
    assert "READY_FOR_HUMAN_REVIEW" not in out.out

    capsys.readouterr()
    code = cmd_review(_args(commit=True, commit_sha=sha, playbook_root=str(checkout), as_json=True))
    out = capsys.readouterr()
    assert code == 0
    payload = json.loads(out.out)
    assert payload["status"] == "ok"
    assert payload["targets"][0]["verdict"] == "NOTHING_TO_REVIEW"
    assert payload["targets"][0]["skip_reason"] == reason


def test_pretty_skip_falls_back_to_report_when_structured_fields_missing():
    pretty = format_pretty(
        {
            "cost_usd": 0,
            "targets": [
                {
                    "target": "org/repo#1",
                    "verdict": "SKIPPED",
                    "score": 0.0,
                    "ci_preflight_failed": True,
                    "report": (
                        "## Code Review: org/repo (github-org-repo-1)\n\n"
                        "### Verdict: SKIPPED\n\n"
                        "Review skipped: CI checks are failing on the PR head "
                        "commit (abc123). Lens agents were not dispatched to "
                        "avoid model spend on known-broken code. Pass "
                        "`-e review_require_ci_passing=false` to bypass.\n\n"
                        "### Failing Checks:\n"
                        "- **ci/unit-tests** (https://ci.example/1)\n"
                        "- **ci/lint** (https://ci.example/2)\n"
                    ),
                }
            ],
        }
    )
    assert "Review skipped: CI checks are failing on the PR head commit" in pretty
    assert "Failing checks:" in pretty
    assert "ci/unit-tests" in pretty
    assert "ci/lint" in pretty
    assert "https://ci.example/1" not in pretty
    assert "review_require_ci_passing=false" in pretty
    assert "## Code Review" not in pretty


def test_pretty_ci_triage_names_job_step_and_error():
    pretty = format_pretty(
        {
            "cost_usd": 0,
            "targets": [
                {
                    "target": "org/repo#7",
                    "verdict": "CI_TRIAGE",
                    "ci_triage": True,
                    "skip_reason": "CI checks are failing. Lenses were not dispatched.",
                    "ci_diagnoses": [
                        {
                            "job": "ci/unit-tests",
                            "step": "Run pytest",
                            "error": "assert False",
                        }
                    ],
                    "scores": {"functionality": 100},
                    "findings_count": {"critical": 1, "major": 0, "minor": 0, "nit": 0},
                    "findings": [
                        {"severity": "critical", "title": "should not print", "file": "a.py", "line": 1}
                    ],
                }
            ],
        }
    )
    assert pretty.startswith("CI_TRIAGE  org/repo#7\n")
    assert "0.0%" not in pretty
    assert "ci/unit-tests" in pretty
    assert "step: Run pytest" in pretty
    assert "assert False" in pretty
    assert "NEEDS_CHANGES" not in pretty
    assert "findings:" not in pretty
    assert "should not print" not in pretty


def test_pretty_nothing_to_triage_is_not_a_review():
    pretty = format_pretty(
        {
            "cost_usd": 0,
            "targets": [
                {
                    "target": "org/repo#7",
                    "verdict": "NOTHING_TO_TRIAGE",
                    "skip_reason": "CI is not failing. There is nothing to triage.",
                }
            ],
        }
    )
    assert pretty.startswith("NOTHING_TO_TRIAGE  org/repo#7\n")
    assert "nothing to triage" in pretty
    assert "%" not in pretty


def test_enrich_prefers_run_scoped_summary_over_canonical(tmp_path):
    canonical = tmp_path / "summary.json"
    scoped = tmp_path / "summary.thisRunOnly0001.json"
    canonical.write_text(
        json.dumps(
            {
                "verdict": "READY_FOR_HUMAN_REVIEW",
                "score_overall": 100.0,
                "scores": {"functionality": 100.0, "security": 100.0, "quality": 100.0},
                "findings_count": {"critical": 0, "major": 0, "minor": 0, "nit": 0},
                "findings": [],
            }
        )
    )
    scoped.write_text(
        json.dumps(
            {
                "verdict": "NEEDS_CHANGES",
                "score_overall": 66.7,
                "scores": {"functionality": 80.0, "security": 50.0, "quality": 70.0},
                "findings_count": {"critical": 0, "major": 1, "minor": 2, "nit": 0},
                "findings": [{"severity": "Major", "file": "x.py"}],
            }
        )
    )
    last_run_file = tmp_path / "last_run.deadbeefdeadbeef.json"
    last_run = {
        "run_id": "deadbeefdeadbeef",
        "targets": [
            {
                "target": "org/repo#1",
                "summary_path": str(canonical),
                "summary_run_scoped_path": str(scoped),
            }
        ],
    }
    document = enrich_last_run(last_run, last_run_file=last_run_file)
    target = document["targets"][0]
    assert target["verdict"] == "NEEDS_CHANGES"
    assert target["score_overall"] == 66.7
    assert target["score"] == 66.7
    assert target["findings_count"]["major"] == 1


def test_enrich_skips_canonical_when_advertised_run_scoped_is_missing(tmp_path):
    canonical = tmp_path / "summary.json"
    canonical.write_text(json.dumps({"verdict": "READY_FOR_HUMAN_REVIEW", "score_overall": 100.0}))
    last_run = {
        "targets": [
            {
                "target": "org/repo#1",
                "verdict": "NEEDS_CHANGES",
                "score": 66.7,
                "summary_path": str(canonical),
                "summary_run_scoped_path": str(tmp_path / "summary.missing.json"),
            }
        ],
    }
    document = enrich_last_run(last_run, last_run_file=tmp_path / "last_run.x.json")
    target = document["targets"][0]
    assert target["verdict"] == "NEEDS_CHANGES"
    assert target["score"] == 66.7
    assert "score_overall" not in target
    assert "scores" not in target


def test_cmd_review_quiet_json_yaml_and_exit(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    cache = home / ".cache" / "ansible-plaibook"
    cache.mkdir(parents=True)

    captured = {}

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        captured["command"] = command
        captured["verbose"] = verbose
        extras = json.loads(command[command.index("-e") + 1])
        path = last_run_path(extras["last_run_id"], home=home)
        path.write_text(
            json.dumps(
                {
                    "run_id": extras["last_run_id"],
                    "status": "ok",
                    "cost_usd": 0.0,
                    "targets": [
                        {
                            "target": "local@HEAD",
                            "verdict": "NEEDS_CHANGES",
                            "score": 40.0,
                        }
                    ],
                }
            )
        )
        return SimpleNamespace(returncode=2, stdout="TASK [noisy]\n", stderr="")

    monkeypatch.setattr("plaibook.cli.find_playbook_root", lambda: checkout)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))

    code = cmd_review(_args(commit=True, playbook_root=str(checkout)))
    out = capsys.readouterr()
    assert code == 2
    assert captured["verbose"] is False
    assert "TASK [noisy]" not in out.out
    assert "NEEDS_CHANGES" in out.out
    assert "40.0%" in out.out

    capsys.readouterr()
    code = cmd_review(_args(commit=True, playbook_root=str(checkout), as_json=True))
    out = capsys.readouterr()
    assert code == 2
    payload = json.loads(out.out)
    assert payload["targets"][0]["verdict"] == "NEEDS_CHANGES"
    assert "TASK [noisy]" not in out.out
    assert "TASK [noisy]" not in out.err

    capsys.readouterr()
    code = cmd_review(_args(commit=True, playbook_root=str(checkout), as_yaml=True))
    out = capsys.readouterr()
    assert code == 2
    parsed = yaml.safe_load(out.out)
    assert parsed["targets"][0]["score"] == 40.0

    capsys.readouterr()
    code = cmd_review(_args(commit=True, playbook_root=str(checkout), as_json=True, verbose=True))
    out = capsys.readouterr()
    assert captured["verbose"] is False
    assert "-v" in captured["command"]
    payload = json.loads(out.out)
    assert payload["targets"][0]["verdict"] == "NEEDS_CHANGES"
    assert "TASK [noisy]" not in out.out
    assert "TASK [noisy]" in out.err
    assert code == 2

    capsys.readouterr()
    code = cmd_review(_args(commit=True, playbook_root=str(checkout), verbose=True))
    assert captured["verbose"] is True
    assert "-v" in captured["command"]
    assert "-vv" not in captured["command"]
    assert code == 2

    capsys.readouterr()
    code = cmd_review(_args(commit=True, playbook_root=str(checkout), debug=True))
    assert captured["verbose"] is True
    assert "-vv" in captured["command"]
    assert code == 2


def test_main_plai_and_plaibook_commit_match(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    (home / ".cache" / "ansible-plaibook").mkdir(parents=True)

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        extras = json.loads(command[command.index("-e") + 1])
        path = last_run_path(extras["last_run_id"], home=home)
        path.write_text(
            json.dumps(
                {
                    "run_id": extras["last_run_id"],
                    "targets": [{"target": "x", "verdict": "READY_FOR_HUMAN_REVIEW", "score": 100}],
                    "cost_usd": 0,
                }
            )
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("plaibook.cli.find_playbook_root", lambda: checkout)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))
    monkeypatch.setattr("plaibook.cli.generate_run_id", lambda: "fixedRunId000001")

    argv = ["review", "--commit", "--root", str(checkout)]
    assert main(argv) == 0
    plai_out = capsys.readouterr().out
    assert main(argv) == 0
    plaibook_out = capsys.readouterr().out
    assert plai_out == plaibook_out
    assert "READY_FOR_HUMAN_REVIEW" in plai_out


def test_quiet_dumps_ansible_output_when_last_run_missing(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    (home / ".cache" / "ansible-plaibook").mkdir(parents=True)

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        return SimpleNamespace(returncode=1, stdout="PLAY [boom]\n", stderr="ERROR: nope\n")

    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))

    code = cmd_review(_args(commit=True, playbook_root=str(checkout)))
    err = capsys.readouterr().err
    assert code == 1
    assert "PLAY [boom]" in err
    assert "ERROR: nope" in err


def test_cmd_review_cache_hit_reads_run_scoped_last_run(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    cache = home / ".cache" / "ansible-plaibook"
    cache.mkdir(parents=True)

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        extras = json.loads(command[command.index("-e") + 1])
        run_id = extras["last_run_id"]
        payload = {
            "run_id": run_id,
            "status": "ok",
            "cost_usd": 0.0,
            "commit": "abc1234",
            "targets": [
                {
                    "target": "org/repo#1",
                    "verdict": "READY_FOR_HUMAN_REVIEW",
                    "score": 100.0,
                    "cache_hit": True,
                    "commit": "abc1234",
                }
            ],
        }
        last_run_path(run_id, home=home).write_text(json.dumps(payload))
        last_run_canonical_path(home=home).write_text(json.dumps(payload))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))
    monkeypatch.setattr("plaibook.cli.resolve_family", lambda **kwargs: None)

    code = cmd_review(_args(commit=True, playbook_root=str(checkout)))
    out = capsys.readouterr()
    assert code == 0
    assert "READY_FOR_HUMAN_REVIEW" in out.out
    assert "same-commit cache hit" in out.out
    assert "without writing" not in out.err


def test_cmd_review_does_not_fall_back_to_canonical_last_run(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    cache = home / ".cache" / "ansible-plaibook"
    cache.mkdir(parents=True)

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        last_run_canonical_path(home=home).write_text(
            json.dumps(
                {
                    "run_id": "otherRunId0000001",
                    "status": "ok",
                    "cost_usd": 0.0,
                    "commit": "deadbee",
                    "targets": [
                        {
                            "target": "other/repo#9",
                            "verdict": "READY_FOR_HUMAN_REVIEW",
                            "score": 100.0,
                        }
                    ],
                }
            )
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))
    monkeypatch.setattr("plaibook.cli.resolve_family", lambda **kwargs: None)

    code = cmd_review(_args(commit=True, playbook_root=str(checkout)))
    out = capsys.readouterr()
    assert code == 2
    assert "READY_FOR_HUMAN_REVIEW" not in out.out
    assert "other/repo#9" not in out.out
    assert "without writing" in out.err


def test_format_elapsed_and_spinner_gate(monkeypatch):
    from io import StringIO

    from plaibook.wait import format_elapsed, spinner_enabled

    assert format_elapsed(0) == "0s"
    assert format_elapsed(7.9) == "7s"
    assert format_elapsed(75) == "1:15"

    quiet = StringIO()
    monkeypatch.delenv("PLAIBOOK_SPINNER", raising=False)
    assert spinner_enabled(quiet) is False

    class Tty(StringIO):
        def isatty(self) -> bool:
            return True

    tty = Tty()
    assert spinner_enabled(tty) is True
    monkeypatch.setenv("PLAIBOOK_SPINNER", "0")
    assert spinner_enabled(tty) is False


def test_terminal_columns_keeps_a_narrow_width(monkeypatch):
    from plaibook.wait import terminal_columns

    class Size:
        columns = 10
        lines = 24

    monkeypatch.setattr("plaibook.wait.os.get_terminal_size", lambda fd: Size())

    class Stream:
        def fileno(self) -> int:
            return 1

    assert terminal_columns(Stream()) == 10


def test_spinner_lines_fit_a_narrow_terminal():
    from plaibook.wait import spinner_lines, visible_width

    label = "Reviewing https://gitlab.example.com/org/repo/-/merge_requests/285"
    line1, line2 = spinner_lines("⠋", label, "0s", "checkout", 10)
    assert visible_width(line1) <= 9
    assert visible_width(line2) <= 9
    assert line1.endswith("0s")
    assert "…" in line1
    assert label not in line1

    tiny1, tiny2 = spinner_lines("⠋", label, "0s", "checkout", 2)
    assert visible_width(tiny1) <= 1
    assert visible_width(tiny2) <= 1


def test_spinner_uses_ansible_teal():
    from plaibook.wait import _ANSIBLE_TEAL, _color_line

    colored = _color_line("⠋ review  0s", "⠋", "0s")
    assert colored.startswith(_ANSIBLE_TEAL)
    assert "38;2;91;189;191" in colored


def test_status_pulse_walks_the_darker_teal():
    from plaibook.wait import _ANSIBLE_TEAL_DEEP, pulse_status, visible_width

    text = "  setup"
    first = pulse_status(text, 0)
    second = pulse_status(text, 1)
    assert visible_width(first) == len(text)
    assert visible_width(second) == len(text)
    assert f"{_ANSIBLE_TEAL_DEEP}s" in first
    assert f"{_ANSIBLE_TEAL_DEEP}e" in second
    assert f"{_ANSIBLE_TEAL_DEEP}s" not in second


def test_wait_spinner_writes_frames_on_tty(monkeypatch):
    import time

    from plaibook.wait import WaitSpinner

    class Tty:
        def __init__(self) -> None:
            self.buf: list[str] = []

        def isatty(self) -> bool:
            return True

        def write(self, s: str) -> int:
            self.buf.append(s)
            return len(s)

        def flush(self) -> None:
            return None

    stream = Tty()
    monkeypatch.delenv("PLAIBOOK_SPINNER", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    with WaitSpinner("Reviewing commit HEAD in .", stream=stream):
        time.sleep(0.2)
    text = "".join(stream.buf)
    assert "Reviewing commit HEAD in ." in text
    assert any(ch in text for ch in "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏")
    assert "\n" in text
    assert "  setup" in text
    assert "\033[?25l" in text
    assert "\033[?25h" in text
    assert "38;2;" not in text


def test_wait_spinner_strips_controls_from_label(monkeypatch):
    from io import StringIO

    from plaibook.wait import WaitSpinner

    stream = StringIO()
    monkeypatch.setenv("PLAIBOOK_SPINNER", "0")
    with WaitSpinner("Reviewing org/repo#1\x1b[31m\rFAKE", stream=stream):
        pass
    text = stream.getvalue()
    assert "\x1b" not in text
    assert "\r" not in text
    assert "FAKE" in text
    assert "Reviewing org/repo#1" in text


def test_wait_spinner_uses_ansible_teal_when_color_enabled(monkeypatch):
    import time

    from plaibook.wait import WaitSpinner

    class Tty:
        def __init__(self) -> None:
            self.buf: list[str] = []

        def isatty(self) -> bool:
            return True

        def write(self, s: str) -> int:
            self.buf.append(s)
            return len(s)

        def flush(self) -> None:
            return None

    stream = Tty()
    monkeypatch.delenv("PLAIBOOK_SPINNER", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("TERM", raising=False)
    with WaitSpinner("Reviewing org/repo#1", stream=stream):
        time.sleep(0.2)
    text = "".join(stream.buf)
    assert "\033[38;2;91;189;191m" in text
    assert "\033[38;2;63;139;147m" in text


def test_wait_spinner_keeps_last_stage_when_progress_file_is_empty(tmp_path):
    from plaibook.wait import WaitSpinner

    progress = tmp_path / "progress.txt"
    progress.write_text("lenses\n")
    spinner = WaitSpinner("Reviewing org/repo#1", progress_file=progress)
    assert spinner._read_detail() == "lenses"
    progress.write_text("")
    assert spinner._read_detail() == "lenses"


def test_wait_spinner_reads_progress_file(tmp_path, monkeypatch):
    import time

    from plaibook.wait import WaitSpinner

    class Tty:
        def __init__(self) -> None:
            self.buf: list[str] = []

        def isatty(self) -> bool:
            return True

        def write(self, s: str) -> int:
            self.buf.append(s)
            return len(s)

        def flush(self) -> None:
            return None

    def wait_until(predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        raise AssertionError("spinner did not show the progress stage in time: " + "".join(stream.buf))

    progress = tmp_path / "progress.txt"
    progress.write_text("lenses\n")
    stream = Tty()
    monkeypatch.delenv("PLAIBOOK_SPINNER", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    with WaitSpinner("Reviewing org/repo#1", stream=stream, progress_file=progress):
        wait_until(lambda: "  lenses" in "".join(stream.buf))
        progress.write_text("explore\n")
        wait_until(lambda: "  explore" in "".join(stream.buf))
    text = "".join(stream.buf)
    assert "  lenses" in text
    assert "  explore" in text


def test_cmd_review_pr_fails_closed_without_openshell(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    called = []

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.openshell_available", lambda: False)
    monkeypatch.setattr("plaibook.cli.running_inside_openshell", lambda: False)
    monkeypatch.setattr("plaibook.cli.reexec_sandbox_runtime", lambda **kwargs: None)
    monkeypatch.setattr(
        "plaibook.cli.run_ansible_playbook",
        lambda *args, **kwargs: called.append(True),
    )

    code = cmd_review(_args(target="org/repo/1", playbook_root=str(checkout)))
    err = capsys.readouterr().err
    assert code == 2
    assert called == []
    assert "require a sandbox" in err


def test_cmd_review_sandbox_runtime_error_stops_before_playbook(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    called = []

    def boom(**_kwargs):
        raise OpenshellSdkError("needs Python 3.11")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.running_inside_openshell", lambda: False)
    monkeypatch.setattr("plaibook.cli.reexec_sandbox_runtime", boom)
    monkeypatch.setattr(
        "plaibook.cli.run_ansible_playbook",
        lambda *args, **kwargs: called.append(True),
    )
    collections = []
    monkeypatch.setattr("plaibook.cli.ensure_collections", lambda *a, **k: collections.append(True))

    code = cmd_review(_args(target="org/repo/1", playbook_root=str(checkout)))
    err = capsys.readouterr().err
    assert code == 2
    assert called == []
    assert collections == []
    assert "needs Python 3.11" in err


def test_cmd_review_protobuf_mismatch_exits_without_traceback(tmp_path, monkeypatch, capsys):
    """plai review prints the upgrade message when OpenShell's import hits VersionError."""
    import builtins

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    called = []
    try:
        from google.protobuf.runtime_version import VersionError
    except ImportError:
        class VersionError(Exception):
            pass

        VersionError.__module__ = "google.protobuf.runtime_version"
    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "openshell" or name.startswith("openshell."):
            raise VersionError(
                "Detected incompatible Protobuf Gencode/Runtime versions when loading "
                "datamodel.proto: gencode 6.31.1 runtime 5.29.6. Runtime version cannot be older "
                "than the linked gencode version."
            )
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.running_inside_openshell", lambda: False)
    # Python 3.10 cannot import OpenShell. The real reexec would build
    # another runtime and os.execv over pytest. Stay in this process and
    # hit the import check that 3.11+ runs.
    monkeypatch.setattr("plaibook.openshell_sdk.interpreter_supports_sdk", lambda _exe: True)

    def fail_prepare(**_kwargs):
        raise AssertionError("must not switch interpreters")

    monkeypatch.setattr("plaibook.openshell_sdk.prepare_sandbox_runtime", fail_prepare)
    monkeypatch.setattr("builtins.__import__", fake_import)
    monkeypatch.setattr(
        "plaibook.cli.run_ansible_playbook",
        lambda *args, **kwargs: called.append(True),
    )
    collections = []
    monkeypatch.setattr("plaibook.cli.ensure_collections", lambda *a, **k: collections.append(True))

    code = cmd_review(_args(target="org/repo/1", playbook_root=str(checkout)))
    err = capsys.readouterr().err
    assert code == 2
    assert called == []
    assert collections == []
    assert "protobuf runtime 5.29.6" in err
    assert "6.31.1" in err
    assert "Upgrade protobuf" in err
    assert "Traceback" not in err


def test_cmd_review_reexecs_before_collections_when_sandboxed(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    (home / ".cache" / "ansible-plaibook").mkdir(parents=True)
    order = []

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        extras = json.loads(command[command.index("-e") + 1])
        path = last_run_path(extras["last_run_id"], home=home)
        path.write_text(json.dumps({"run_id": extras["last_run_id"], "status": "ok", "targets": []}))
        order.append("playbook")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.openshell_available", lambda: True)
    monkeypatch.setattr("plaibook.cli.running_inside_openshell", lambda: False)
    monkeypatch.setattr("plaibook.cli.reexec_sandbox_runtime", lambda **kwargs: order.append("reexec"))
    monkeypatch.setattr("plaibook.cli.ensure_collections", lambda *a, **k: order.append("collections"))
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))

    code = cmd_review(_args(target="org/repo/1", playbook_root=str(checkout), use_sandbox=True))
    assert code == 0
    assert order[:2] == ["reexec", "collections"]


def test_cmd_review_installs_openai_provider_sdk(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    (home / ".cache" / "ansible-plaibook").mkdir(parents=True)
    families = []

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        extras = json.loads(command[command.index("-e") + 1])
        path = last_run_path(extras["last_run_id"], home=home)
        path.write_text(json.dumps({"run_id": extras["last_run_id"], "status": "ok", "targets": []}))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))
    monkeypatch.setattr("plaibook.cli.ensure_provider_sdk", lambda family, **kwargs: families.append(family))

    code = cmd_review(
        _args(
            commit=True,
            playbook_root=str(checkout),
            cli_extra_vars=["agent_family=openai"],
        )
    )
    assert code == 0
    assert families == ["openai"]


def test_load_vars_malformed_yaml_is_config_error(tmp_path):
    from plaibook.config import ConfigError, load_vars

    path = tmp_path / "vars.yml"
    path.write_text("agent_family: [unterminated\n", encoding="utf-8")
    try:
        load_vars(path=path)
    except ConfigError as exc:
        assert str(path) in str(exc)
        assert "cannot parse" in str(exc)
    else:
        raise AssertionError("expected ConfigError")


def test_load_vars_non_mapping_is_config_error(tmp_path):
    from plaibook.config import ConfigError, load_vars

    path = tmp_path / "vars.yml"
    path.write_text("", encoding="utf-8")
    assert load_vars(path=path) == {}
    path.write_text("[]\n", encoding="utf-8")
    try:
        load_vars(path=path)
    except ConfigError as exc:
        assert str(path) in str(exc)
        assert "mapping" in str(exc)
    else:
        raise AssertionError("expected ConfigError")
    path.write_text("agent_family: gemini\n", encoding="utf-8")
    assert load_vars(path=path)["agent_family"] == "gemini"


def test_cmd_review_non_mapping_vars_yml(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    xdg = tmp_path / "xdg"
    (xdg / "ansible-plaibook").mkdir(parents=True)
    (xdg / "ansible-plaibook" / "vars.yml").write_text("- not-a-mapping\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.delenv("ANSIBLE_REVIEW_AGENT_FAMILY", raising=False)
    monkeypatch.setattr("plaibook.cli.openshell_available", lambda: True)

    code = cmd_review(_args(commit=True, playbook_root=str(checkout)))
    err = capsys.readouterr().err
    assert code == 2
    assert "mapping" in err
    assert "vars.yml" in err


def test_cmd_review_malformed_vars_yml(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    xdg = tmp_path / "xdg"
    (xdg / "ansible-plaibook").mkdir(parents=True)
    (xdg / "ansible-plaibook" / "vars.yml").write_text("agent_family: [\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.delenv("ANSIBLE_REVIEW_AGENT_FAMILY", raising=False)
    monkeypatch.setattr("plaibook.cli.openshell_available", lambda: True)

    code = cmd_review(_args(commit=True, playbook_root=str(checkout)))
    err = capsys.readouterr().err
    assert code == 2
    assert "cannot parse" in err
    assert "vars.yml" in err


def test_playbook_timeout_seconds_rejects_non_positive(monkeypatch):
    from plaibook.playbook import playbook_timeout_seconds

    monkeypatch.delenv("PLAIBOOK_PLAYBOOK_TIMEOUT", raising=False)
    assert playbook_timeout_seconds() == 3600
    monkeypatch.setenv("PLAIBOOK_PLAYBOOK_TIMEOUT", "0")
    try:
        playbook_timeout_seconds()
    except ValueError as exc:
        assert "PLAIBOOK_PLAYBOOK_TIMEOUT" in str(exc)
    else:
        raise AssertionError("expected ValueError")
    monkeypatch.setenv("PLAIBOOK_PLAYBOOK_TIMEOUT", "inf")
    try:
        playbook_timeout_seconds()
    except ValueError as exc:
        assert "finite" in str(exc)
    else:
        raise AssertionError("expected ValueError for inf")
    monkeypatch.setenv("PLAIBOOK_PLAYBOOK_TIMEOUT", "nan")
    try:
        playbook_timeout_seconds()
    except ValueError as exc:
        assert "finite" in str(exc)
    else:
        raise AssertionError("expected ValueError for nan")


def test_run_ansible_playbook_times_out(tmp_path, monkeypatch):
    from plaibook.playbook import PlaybookTimeoutError, run_ansible_playbook

    monkeypatch.setenv("PLAIBOOK_PLAYBOOK_TIMEOUT", "0.2")
    (tmp_path / "ansible.cfg").write_text("[defaults]\n")
    try:
        run_ansible_playbook(["sleep", "10"], playbook_root=tmp_path, verbose=False)
    except PlaybookTimeoutError as exc:
        assert exc.seconds == 0.2
        assert "timeout" in str(exc)
    else:
        raise AssertionError("expected PlaybookTimeoutError")


def _pid_is_dead(pid: int, timeout: float = 2.0) -> bool:
    import os
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        time.sleep(0.02)
    return False


@pytest.mark.parametrize("verbose", [False, True])
def test_run_ansible_playbook_keyboard_interrupt_kills_process_group(tmp_path, monkeypatch, verbose):
    """Ctrl-C during communicate kills the playbook group and does not chain KeyboardInterrupt."""
    import os
    import signal
    import subprocess
    import time
    import traceback

    from plaibook.playbook import PlaybookInterruptedError, run_ansible_playbook

    leader_file = tmp_path / "leader.pid"
    child_file = tmp_path / "child.pid"
    holder: dict[str, int] = {}
    killpg_calls: list[tuple[int, int]] = []
    real_killpg = os.killpg

    def spy_killpg(pid: int, sig: int) -> None:
        killpg_calls.append((pid, sig))
        real_killpg(pid, sig)

    real_popen = subprocess.Popen

    def wrapping_popen(*args, **kwargs):
        if kwargs.get("start_new_session") is not True:
            return real_popen(*args, **kwargs)
        proc = real_popen(*args, **kwargs)
        holder["pid"] = proc.pid

        def communicate(timeout=None):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if leader_file.is_file() and child_file.is_file():
                    leader_txt = leader_file.read_text().strip()
                    child_txt = child_file.read_text().strip()
                    if leader_txt and child_txt:
                        holder["leader"] = int(leader_txt)
                        holder["child"] = int(child_txt)
                        break
                time.sleep(0.01)
            else:
                raise AssertionError("playbook process group did not record its pids")
            assert os.getpgid(holder["leader"]) == holder["leader"]
            assert os.getpgid(holder["child"]) == holder["leader"]
            assert holder["leader"] != os.getpgrp()
            raise KeyboardInterrupt

        proc.communicate = communicate
        return proc

    monkeypatch.setenv("PLAIBOOK_PLAYBOOK_TIMEOUT", "5")
    monkeypatch.setattr("plaibook.playbook.os.killpg", spy_killpg)
    monkeypatch.setattr("plaibook.playbook.subprocess.Popen", wrapping_popen)
    (tmp_path / "ansible.cfg").write_text("[defaults]\n")
    command = [
        "bash",
        "-c",
        'echo $$ > "$1"; sleep 30 & echo $! > "$2"; wait',
        "bash",
        str(leader_file),
        str(child_file),
    ]
    try:
        try:
            run_ansible_playbook(command, playbook_root=tmp_path, verbose=verbose, home=tmp_path / "home")
        except PlaybookInterruptedError as exc:
            interrupted = exc
        except KeyboardInterrupt:
            pytest.fail("KeyboardInterrupt escaped run_ansible_playbook")
        else:
            pytest.fail("expected PlaybookInterruptedError")

        assert holder["leader"] == holder["pid"]
        assert killpg_calls == [(holder["leader"], signal.SIGKILL)]
        assert _pid_is_dead(holder["leader"])
        assert _pid_is_dead(holder["child"])
        assert interrupted.command == command
        assert interrupted.__cause__ is None
        assert interrupted.__suppress_context__ is True
        rendered = "".join(traceback.format_exception(type(interrupted), interrupted, interrupted.__traceback__))
        assert "KeyboardInterrupt" not in rendered
    finally:
        pid = holder.get("pid")
        if pid:
            try:
                real_killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for extra in (holder.get("leader"), holder.get("child"), holder.get("pid")):
            if not extra:
                continue
            try:
                os.kill(extra, signal.SIGKILL)
            except ProcessLookupError:
                pass


class _CapturedStream:
    def __init__(self, tty: bool) -> None:
        self._tty = tty
        self.buf: list[str] = []

    def isatty(self) -> bool:
        return self._tty

    def write(self, data: str) -> int:
        self.buf.append(data)
        return len(data)

    def flush(self) -> None:
        return None

    def text(self) -> str:
        return "".join(self.buf)


@pytest.mark.parametrize(
    ("extra_args", "tty"),
    [
        pytest.param([], True, id="spinner"),
        pytest.param([], False, id="quiet"),
        pytest.param(["-v"], False, id="verbose"),
    ],
)
def test_review_ctrl_c_exits_130_without_traceback(tmp_path, monkeypatch, extra_args, tty):
    """KeyboardInterrupt in communicate kills the child and the CLI exits 130."""
    import os
    import signal
    import subprocess

    home = tmp_path / "home"
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    holder: dict[str, int] = {}
    killpg_calls: list[tuple[int, int]] = []
    real_killpg = os.killpg
    real_popen = subprocess.Popen

    def spy_killpg(pid: int, sig: int) -> None:
        killpg_calls.append((pid, sig))
        real_killpg(pid, sig)

    def wrapping_popen(*args, **kwargs):
        if kwargs.get("start_new_session") is not True:
            return real_popen(*args, **kwargs)
        proc = real_popen(*args, **kwargs)
        holder["pid"] = proc.pid

        def communicate(timeout=None):
            raise KeyboardInterrupt

        proc.communicate = communicate
        return proc

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("ANSIBLE_REVIEW_AGENT_FAMILY", "gemini")
    monkeypatch.setenv("PLAIBOOK_PLAYBOOK_TIMEOUT", "5")
    monkeypatch.delenv("PLAIBOOK_SPINNER", raising=False)
    monkeypatch.setattr("plaibook.playbook.os.killpg", spy_killpg)
    monkeypatch.setattr("plaibook.playbook.subprocess.Popen", wrapping_popen)
    monkeypatch.setattr("plaibook.cli.build_ansible_command", lambda **kwargs: ["sleep", "30"])
    stderr = _CapturedStream(tty)
    monkeypatch.setattr("plaibook.cli.sys.stderr", stderr)
    monkeypatch.setattr("plaibook.cli.sys.stdout", _CapturedStream(False))

    class _Stdin:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr("plaibook.cli.sys.stdin", _Stdin())
    try:
        code = main(["review", "--commit", "--no-sandbox", "--root", str(checkout), *extra_args])
        text = stderr.text()
        assert code == 130
        assert "Traceback" not in text
        assert "KeyboardInterrupt" not in text
        assert killpg_calls == [(holder["pid"], signal.SIGKILL)]
        assert _pid_is_dead(holder["pid"])
        scratch = home / ".cache" / "ansible-plaibook" / "tmp"
        names = [path.name for path in scratch.iterdir()] if scratch.is_dir() else []
        assert not any(name.startswith("plaibook-task-failures-") for name in names)
        assert not any(name.startswith("plaibook-progress-") for name in names)
        if tty and not extra_args:
            assert "\033[?25l" in text
            assert "\033[?25h" in text
        if extra_args == ["-v"] or not tty:
            assert "\033[?25h" not in text
    finally:
        pid = holder.get("pid")
        if pid:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_main_keyboard_interrupt_returns_130_without_traceback(monkeypatch, capsys):
    def boom(args):
        raise KeyboardInterrupt

    monkeypatch.setattr("plaibook.cli.cmd_review", boom)
    code = main(["review", "--commit"])
    captured = capsys.readouterr()
    assert code == 130
    assert "Traceback" not in captured.err
    assert "KeyboardInterrupt" not in captured.err
    assert captured.out == ""


def test_extra_vars_rejects_last_run_id_override():
    try:
        extra_vars_from_args(
            _args(target="org/repo/1", cli_extra_vars=["last_run_id=attacker"]),
            "runId0123456789",
        )
    except ValueError as exc:
        assert "last_run_id" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_running_inside_openshell_ignores_endpoint_only(tmp_path):
    from plaibook.config import running_inside_openshell

    missing = tmp_path / "no-jwt"
    assert (
        running_inside_openshell(
            env={"OPENSHELL_ENDPOINT": "https://gateway.example"},
            jwt_path=missing,
        )
        is False
    )
    assert (
        running_inside_openshell(
            env={"OPENSHELL_SANDBOX": "box-1", "OPENSHELL_SANDBOX_ID": "abc"},
            jwt_path=missing,
        )
        is False
    )
    jwt = tmp_path / "sandbox.jwt"
    jwt.write_text("x")
    assert running_inside_openshell(env={}, jwt_path=jwt) is True


def test_save_vars_oserror_is_config_error(tmp_path):
    from plaibook.config import ConfigError, save_vars

    blocker = tmp_path / "notdir"
    blocker.write_text("x", encoding="utf-8")
    try:
        save_vars({"agent_family": "gemini"}, path=blocker / "vars.yml")
    except ConfigError as exc:
        assert "cannot write" in str(exc)
    else:
        raise AssertionError("expected ConfigError")


def test_pretty_strips_c1_bidi_and_zero_width():
    payload = "SAFE\u009b[2J\u202eHIDDEN\u200bZW"
    pretty = format_pretty(
        {
            "targets": [
                {
                    "target": "org/repo#1",
                    "verdict": "NEEDS_CHANGES",
                    "score": 50,
                    "findings": [
                        {
                            "severity": "Major",
                            "file": "app.py",
                            "line": 1,
                            "title": payload,
                            "description": "why " + payload,
                        }
                    ],
                    "report": "report " + payload,
                }
            ]
        },
        full=True,
    )
    assert "\u009b" not in pretty
    assert "\u202e" not in pretty
    assert "\u200b" not in pretty
    assert "SAFE" in pretty
    assert "HIDDEN" in pretty
    assert "ZW" in pretty
    assert "[2J" in pretty


def test_pretty_strips_ansi_from_findings_and_report():
    bell = "\x1b[31mRED\x1b[0m\rINJECT"
    pretty = format_pretty(
        {
            "targets": [
                {
                    "target": "org/repo#1",
                    "verdict": "NEEDS_CHANGES",
                    "score": 50,
                    "findings": [
                        {
                            "severity": "Major",
                            "file": "app.py",
                            "line": 1,
                            "title": bell,
                            "description": "why " + bell,
                        }
                    ],
                    "report": "report " + bell,
                }
            ]
        },
        full=True,
    )
    assert "\x1b" not in pretty
    assert "\r" not in pretty
    assert "INJECT" in pretty
    assert "RED" in pretty


def test_footer_labels_a_subscription_cost_and_names_unpriced_models():
    pretty = format_pretty(
        {
            "status": "ok",
            "cost_usd": 0.29,
            "cost_basis": "api_equivalent",
            "unpriced_models": ["claude-haiku-5-5"],
            "targets": [],
        }
    )
    assert (
        "cost: $0.2900 (API-equivalent, not billed on the subscription; "
        "no price on file for claude-haiku-5-5)"
    ) in pretty


def test_footer_keeps_a_plain_api_cost_unlabelled():
    pretty = format_pretty(
        {"status": "ok", "cost_usd": 0.0015, "cost_basis": "api", "unpriced_models": [], "targets": []}
    )
    assert "  cost: $0.0015\n" in pretty + "\n"


def test_pretty_collapses_newlines_in_single_line_fields():
    pretty = format_pretty(
        {
            "status": "ok\nFAKE_STATUS",
            "last_run_path": "/tmp/last\nrun.json",
            "cost_usd": "1.5\nUSD",
            "targets": [
                {
                    "target": "org/repo#1\nFAKE_TARGET",
                    "verdict": "NEEDS_CHANGES\nFAKE_VERDICT",
                    "score": 50,
                    "scores": {"functionality": 90, "evil\nkey": 1},
                    "findings_path": "/tmp/findings.md\nFAKE_PATH",
                    "commit": "abc\ndef",
                    "cache_hit": True,
                    "findings": [
                        {
                            "severity": "Major",
                            "file": "app.py\n/etc/passwd",
                            "line": "1\n2",
                            "title": "title\nmore",
                            "description": "why\nline",
                        }
                    ],
                    "report": "report line 1\nreport line 2",
                }
            ],
        },
        full=True,
    )
    assert "\r" not in pretty
    assert "FAKE_TARGET" in pretty
    assert "FAKE_VERDICT" in pretty
    assert "FAKE_PATH" in pretty
    body_lines = [line for line in pretty.splitlines() if line]
    assert "FAKE_TARGET" not in body_lines
    assert "FAKE_VERDICT" not in body_lines
    assert "FAKE_PATH" not in body_lines
    assert "report line 1" in pretty
    assert "report line 2" in pretty
    header = next(line for line in pretty.splitlines() if "NEEDS_CHANGES" in line)
    assert "FAKE_VERDICT" in header
    assert "FAKE_TARGET" in header


def test_pretty_status_error_are_single_line():
    pretty = format_pretty({"status": "failed\nX", "error": "boom\nline2"})
    lines = [line for line in pretty.splitlines() if line]
    assert lines[0] == "status: failed X"
    assert lines[1] == "boom line2"


def test_load_json_corrupt_is_summary_error(tmp_path):
    from plaibook.summary import SummaryError, load_json

    path = tmp_path / "last_run.x.json"
    path.write_text("{truncated", encoding="utf-8")
    try:
        load_json(path)
    except SummaryError as exc:
        assert str(path) in str(exc)
        assert "cannot parse" in str(exc)
    else:
        raise AssertionError("expected SummaryError")
    path.write_text("[]", encoding="utf-8")
    try:
        load_json(path)
    except SummaryError as exc:
        assert "JSON object" in str(exc)
    else:
        raise AssertionError("expected SummaryError")


def test_cmd_review_corrupt_last_run(tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "review.yml").write_text("---\n")
    (checkout / "ansible.cfg").write_text("[defaults]\n")
    home = tmp_path / "home"
    (home / ".cache" / "ansible-plaibook").mkdir(parents=True)

    def fake_run(command, *, playbook_root, verbose, env=None, tmp_dir=None):
        extras = json.loads(command[command.index("-e") + 1])
        path = last_run_path(extras["last_run_id"], home=home)
        path.write_text("{truncated", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr("plaibook.cli.run_ansible_playbook", fake_run)
    monkeypatch.setattr(
        "plaibook.cli.build_ansible_command",
        lambda **kwargs: build_ansible_command(ansible_bin="ansible-playbook", **kwargs),
    )
    monkeypatch.setattr("plaibook.cli.last_run_path", lambda run_id: last_run_path(run_id, home=home))
    monkeypatch.setattr("plaibook.cli.resolve_family", lambda **kwargs: None)

    code = cmd_review(_args(commit=True, playbook_root=str(checkout)))
    err = capsys.readouterr().err
    assert code == 2
    assert "cannot parse" in err
    assert "Traceback" not in err


def test_review_refuses_python_315_before_ansible(monkeypatch, capsys):
    def refuse():
        raise UnsupportedPythonError("Python 3.15 is not supported. plaibook supports Python 3.10 through 3.14.")

    monkeypatch.setattr("plaibook.cli.require_supported_python", refuse)
    code = main(["review"])
    err = capsys.readouterr().err
    assert code == 2
    assert "Python 3.15 is not supported" in err
    assert "3.10 through 3.14" in err


def test_relative_repo_path_is_resolved_for_the_playbook(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    extras = extra_vars_from_args(_args(commit=True, repo_path="."), "runId0123456789")
    assert extras["repo_path"] == os.getcwd()


def test_format_pretty_names_the_provider_collection_and_model():
    from plaibook.summary import format_pretty as render

    text = render(
        {
            "agent_family": "openai",
            "collection": "aknochow.openai@3657a67",
            "models": ["gpt-6-luna"],
            "effort": "high",
            "targets": [],
        }
    )
    assert "provider: openai · aknochow.openai@3657a67 · gpt-6-luna · effort high" in text


def test_provider_line_all_stages_one_model_is_byte_identical_to_the_flat_footer():
    # The compatibility bar: when every stage used the same model, the
    # per-stage footer must render exactly what the pre-attribution
    # footer rendered, not a redundant "lens/verify/explore <model>".
    from plaibook.summary import format_pretty as render

    legacy = render(
        {
            "agent_family": "openai",
            "collection": "aknochow.openai@3657a67",
            "models": ["gpt-6-luna"],
            "effort": "lens default, tools none",
            "agents_dispatched": 5,
            "targets": [],
        }
    ).splitlines()
    staged = render(
        {
            "agent_family": "openai",
            "collection": "aknochow.openai@3657a67",
            "models": ["gpt-6-luna"],
            "models_by_stage": {"lens": ["gpt-6-luna"], "verify": ["gpt-6-luna"], "explore": ["gpt-6-luna"]},
            "effort": "lens default, tools none",
            "agents_dispatched": 5,
            "targets": [],
        }
    ).splitlines()
    assert staged == legacy


def test_provider_line_names_stages_when_models_differ():
    from plaibook.summary import format_pretty as render

    text = render(
        {
            "agent_family": "openai",
            "collection": "aknochow.openai@3657a67",
            "models": ["gpt-6-luna", "claude-haiku-4-5"],
            "models_by_stage": {"lens": ["gpt-6-luna"], "verify": ["claude-haiku-4-5"], "explore": ["gpt-6-luna"]},
            "effort": "high",
            "targets": [],
        }
    )
    provider = (
        "provider: openai · aknochow.openai@3657a67 · "
        "lens/explore gpt-6-luna, verify claude-haiku-4-5 · effort high"
    )
    assert provider in text


def test_provider_line_lists_every_model_per_stage_in_dispatch_order():
    # Multi-model lens dispatch (review_lens_models): one stage, two
    # models, each named with its stage so the attribution stays unambiguous.
    from plaibook.summary import format_pretty as render

    text = render(
        {
            "agent_family": "openai",
            "collection": "aknochow.openai@3657a67",
            "models_by_stage": {"lens": ["grok-4.7", "gpt-6-luna"], "verify": [], "explore": []},
            "targets": [],
        }
    )
    assert "provider: openai · aknochow.openai@3657a67 · lens grok-4.7, lens gpt-6-luna" in text


def test_provider_line_skips_stages_that_did_not_run():
    # Stages with no calls (explore here) are absent from the footer
    # rather than rendered as empty groups.
    from plaibook.summary import format_pretty as render

    text = render(
        {
            "agent_family": "openai",
            "collection": "aknochow.openai@3657a67",
            "models_by_stage": {"lens": ["gpt-6-luna"], "verify": ["claude-haiku-4-5"], "explore": []},
            "targets": [],
        }
    )
    assert "provider: openai · aknochow.openai@3657a67 · lens gpt-6-luna, verify claude-haiku-4-5" in text
    assert "explore" not in text


def test_provider_line_keeps_models_from_unmapped_dispatch_labels():
    # Regression: a dispatch recorded under a lens label outside the
    # stage map must still be named (bare), as the pre-change flat
    # footer did -- found by the self-review of this branch itself.
    from plaibook.summary import format_pretty as render

    text = render(
        {
            "agent_family": "openai",
            "collection": "aknochow.openai@3657a67",
            "models": ["gpt-6-luna", "brand-new-agent-model"],
            "models_by_stage": {"lens": ["gpt-6-luna"], "verify": [], "explore": []},
            "targets": [],
        }
    )
    assert "provider: openai · aknochow.openai@3657a67 · lens gpt-6-luna, brand-new-agent-model" in text


def test_provider_line_falls_back_to_the_flat_list_when_models_by_stage_is_absent():
    # Old last_run documents, written before per-stage attribution.
    from plaibook.summary import format_pretty as render

    text = render(
        {
            "agent_family": "openai",
            "collection": "aknochow.openai@3657a67",
            "models": ["gpt-6-luna", "claude-haiku-4-5"],
            "effort": "high",
            "targets": [],
        }
    )
    assert "provider: openai · aknochow.openai@3657a67 · gpt-6-luna, claude-haiku-4-5 · effort high" in text


def test_provider_line_omits_models_when_no_calls_ran():
    # Same-commit cache hit: no agent calls, no models segment at all.
    from plaibook.summary import format_pretty as render

    text = render(
        {
            "agent_family": "openai",
            "collection": "aknochow.openai@3657a67",
            "models": [],
            "models_by_stage": {"lens": [], "verify": [], "explore": []},
            "targets": [],
        }
    )
    assert "provider: openai · aknochow.openai@3657a67" in text
    assert "effort" not in text


def test_format_pretty_names_lens_model_failures():
    from plaibook.summary import format_pretty as render

    text = render(
        {
            "verdict": "NEEDS_CHANGES",
            "targets": [
                {
                    "target": "org/repo#1",
                    "verdict": "NEEDS_CHANGES",
                    "score": 90,
                    "lens_model_failures": [{"model": "grok-4.7", "error": "boom"}],
                    "findings": [],
                }
            ],
        }
    )
    assert "lens model failures (grok-4.7): findings from the failed lens(es) are absent" in text


def test_format_pretty_empty_target_failures_do_not_inherit_the_document_list():
    # Multi-target run: the failing target names its model; a clean
    # target with an explicit empty list must show nothing, not the
    # other target's failures (document-level fallback is only for
    # entries that lack the field entirely).
    from plaibook.summary import format_pretty as render

    text = render(
        {
            "lens_model_failures": [{"model": "grok-4.7", "error": "boom"}],
            "targets": [
                {
                    "target": "org/failing#1",
                    "verdict": "NEEDS_CHANGES",
                    "score": 90,
                    "lens_model_failures": [{"model": "grok-4.7", "error": "boom"}],
                    "findings": [],
                },
                {
                    "target": "org/clean#2",
                    "verdict": "READY_FOR_HUMAN_REVIEW",
                    "score": 100,
                    "lens_model_failures": [],
                    "findings": [],
                },
            ],
        }
    )
    clean_section = text.split("org/clean#2", 1)[1].split("\n\n", 1)[0]
    assert "lens model failures" not in clean_section
    assert "grok-4.7" in text.split("org/failing#1", 1)[1].split("\n\n", 1)[0]


def test_format_pretty_falls_back_to_document_failures_for_old_target_entries():
    # Targets written before the per-target field existed.
    from plaibook.summary import format_pretty as render

    text = render(
        {
            "lens_model_failures": [{"model": "grok-4.7", "error": "boom"}],
            "targets": [{"target": "org/repo#1", "verdict": "NEEDS_CHANGES", "findings": []}],
        }
    )
    assert "lens model failures (grok-4.7)" in text


def test_format_pretty_omits_an_unknown_provider():
    from plaibook.summary import format_pretty as render

    assert "provider:" not in render({"agent_family": "unknown", "targets": []})


def test_footer_reports_the_last_rate_limit_event():
    pretty = format_pretty(
        {
            "status": "ok",
            "rate_limit": {
                "status": "allowed_warning",
                "rate_limit_type": "five_hour",
                "utilization": 0.82,
                "resets_at": 1767225600,
                "overage_status": None,
            },
            "targets": [],
        }
    )
    line = next(text for text in pretty.splitlines() if text.startswith("  quota: "))
    assert line.startswith("  quota: five_hour window, near the limit, 82% used, resets 20")


def test_footer_quota_line_skips_fields_the_event_left_out():
    pretty = format_pretty(
        {
            "status": "ok",
            "rate_limit": {"status": "allowed", "rate_limit_type": "five_hour", "utilization": None},
            "targets": [],
        }
    )
    assert "  quota: five_hour window, within the limit" in pretty.splitlines()


def test_footer_has_no_quota_line_without_an_event():
    for event in (None, {}, "five_hour"):
        pretty = format_pretty({"status": "ok", "rate_limit": event, "targets": []})
        assert "quota:" not in pretty


def test_format_pretty_names_the_failed_lens_per_model():
    from plaibook.summary import format_pretty as render

    text = render(
        {
            "targets": [
                {
                    "target": "org/repo#1",
                    "verdict": "NEEDS_CHANGES",
                    "score": 90,
                    "lens_model_failures": [
                        {"model": "grok-4.7", "lens": "review", "error": "boom"},
                        {"model": "gpt-6-luna", "lens": "both", "error": "kaput"},
                    ],
                    "findings": [],
                }
            ],
        }
    )
    assert (
        "lens model failures (grok-4.7 (review lens), gpt-6-luna (both lenses)): "
        "findings from the failed lens(es) are absent" in text
    )


def test_progress_lens_family_parser_matches_both_labels():
    # The task name changed from agent_family= to review_agent_family=
    # when the review pipeline split its family var; the spinner's
    # detail parser must recognize BOTH so old and new playbook output
    # render provider detail (a PR review caught the stale regex).
    from plaibook.progress import detail_for_task

    old_label = detail_for_task(
        "Dispatch lenses via provider-native module (agent_family=openai)"
    )
    new_label = detail_for_task(
        "Dispatch lenses via provider-native module (review_agent_family=openai)"
    )
    assert old_label == "security + review (openai)"
    assert new_label == "security + review (openai)"
    assert detail_for_task(
        "Dispatch lenses via provider-native module (review_agent_family=claude_cli)"
    ) == "security + review (claude_cli)"
