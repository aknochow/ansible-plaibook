# -*- coding: utf-8 -*-
"""plai config: list, set, add and remove operator settings in vars.yml."""

from __future__ import annotations

import stat

import pytest
import yaml

from plaibook import cli
from plaibook.cli import main
from plaibook.config import ConfigError
from plaibook.operator_config import HIDDEN, HIDDEN_UNKNOWN, masked_settings, parse_value, render


@pytest.fixture
def vars_file(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path / "ansible-plaibook" / "vars.yml"


def _read(path):
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def test_list_on_a_missing_file_prints_only_the_path(vars_file, capsys):
    assert main(["config"]) == 0
    assert capsys.readouterr().out.strip() == f"# {vars_file}"
    assert not vars_file.exists()


def test_set_reads_yaml_scalars_and_creates_a_private_file(vars_file):
    assert main(["config", "set", "agent_family", "openai"]) == 0
    assert main(["config", "set", "review_log_retention_days", "7"]) == 0
    assert main(["config", "set", "review_explore_enabled", "false"]) == 0
    assert _read(vars_file) == {
        "agent_family": "openai",
        "review_log_retention_days": 7,
        "review_explore_enabled": False,
    }
    assert stat.S_IMODE(vars_file.stat().st_mode) == 0o600


def test_set_keeps_other_settings_and_the_file_mode(vars_file):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text("agent_family: claude\nkeep: [a, b]\n", encoding="utf-8")
    vars_file.chmod(0o640)
    assert main(["config", "set", "agent_family", "openai"]) == 0
    assert _read(vars_file) == {"agent_family": "openai", "keep": ["a", "b"]}
    assert stat.S_IMODE(vars_file.stat().st_mode) == 0o640


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("agent_family", "cursor", "agent_family must be one of"),
        ("agent_family", "nope", "agent_family must be one of"),
        ("review_log_retention_days", "-1", "review_log_retention_days"),
        ("OPENAI_API_KEY", "x", "secret"),
        ("github_token", "x", "secret"),
        ("bad-name", "x", "not a setting name"),
        ("agent_family", "[a, b]", "one value"),
        ("agent_family", "", "empty value"),
        ("plai_skill", "on", "enabled or disabled"),
    ],
)
def test_set_refuses(vars_file, capsys, key, value, message):
    assert main(["config", "set", key, value]) == 2
    assert message in capsys.readouterr().err
    assert not vars_file.exists()


def test_set_plai_skill_is_plai_skill_enable(vars_file, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_cmd_update_skill", lambda choice: seen.append(choice) or 0)
    assert main(["config", "set", "plai_skill", "disabled"]) == 0
    assert seen == ["disabled"]


def test_add_and_remove_list_items(vars_file, capsys):
    assert main(["config", "add", "review_neutralization_org_patterns", "a"]) == 0
    assert main(["config", "add", "review_neutralization_org_patterns", "b"]) == 0
    assert main(["config", "add", "review_neutralization_org_patterns", "a"]) == 0
    assert "Nothing changed" in capsys.readouterr().out
    assert _read(vars_file)["review_neutralization_org_patterns"] == ["a", "b"]
    assert main(["config", "remove", "review_neutralization_org_patterns", "a"]) == 0
    assert _read(vars_file)["review_neutralization_org_patterns"] == ["b"]
    assert main(["config", "remove", "review_neutralization_org_patterns"]) == 0
    assert "review_neutralization_org_patterns" not in _read(vars_file)
    assert main(["config", "remove", "review_neutralization_org_patterns"]) == 0
    assert "not set" in capsys.readouterr().out


def test_add_refuses_an_unset_scalar_setting(vars_file, capsys):
    assert main(["config", "add", "review_explore_enabled", "true"]) == 2
    assert "not a list" in capsys.readouterr().err
    assert not vars_file.exists()


def test_a_missing_defaults_file_in_a_playbook_tree_is_an_error(vars_file, monkeypatch, tmp_path, capsys):
    from plaibook import operator_config

    root = tmp_path / "tree"
    root.mkdir()
    (root / "review.yml").write_text("- hosts: localhost\n", encoding="utf-8")
    monkeypatch.setattr("plaibook.playbook.find_playbook_root", lambda *a, **k: root)
    operator_config.declared_settings.cache_clear()
    try:
        assert main(["config", "set", "agent_family", "openai"]) == 2
        assert "settings list" in capsys.readouterr().err
    finally:
        operator_config.declared_settings.cache_clear()


def test_add_refuses_a_scalar_setting_stored_as_a_list(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text("review_extra_notes: [one]\n", encoding="utf-8")
    assert main(["config", "add", "review_extra_notes", "two"]) == 2
    assert "not a list" in capsys.readouterr().err
    assert _read(vars_file)["review_extra_notes"] == ["one"]


def test_save_vars_waits_for_the_vars_lock(vars_file):
    import threading

    from plaibook import operator_config
    from plaibook.config import save_vars

    done = threading.Event()
    with operator_config._locked(None):
        worker = threading.Thread(target=lambda: (save_vars({"plai_skill": "enabled"}), done.set()))
        worker.start()
        assert not done.wait(0.3)
    worker.join(5)
    assert done.is_set()
    assert _read(vars_file)["plai_skill"] == "enabled"


def test_add_refuses_a_scalar_setting(vars_file, capsys):
    assert main(["config", "set", "review_extra_notes", "one"]) == 0
    assert main(["config", "add", "review_extra_notes", "x"]) == 2
    assert "not a list" in capsys.readouterr().err
    assert main(["config", "remove", "review_extra_notes", "one"]) == 2


def test_list_never_prints_a_secret_value(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text(
        "agent_family: openai\nopenai_api_key: sk-SECRET\nreview_screen_diff_comments:\n  password: hunter2\n  ok: 1\n",
        encoding="utf-8",
    )
    assert main(["config", "list"]) == 0
    out = capsys.readouterr().out
    assert "sk-SECRET" not in out and "hunter2" not in out
    assert "agent_family: openai" in out and "openai_api_key: " + HIDDEN_UNKNOWN in out
    assert "review_screen_diff_comments: {ok: 1, password:" in out


def test_a_broken_file_is_reported(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text("a: [\n", encoding="utf-8")
    assert main(["config", "list"]) == 2
    assert "cannot parse" in capsys.readouterr().err


@pytest.mark.parametrize(
    "name",
    ["review_xai_max_tokens", "review_gemini_max_output_tokens", "review_openai_max_completion_tokens",
     "review_openai_continuity_max_completion_tokens", "input_tokens", "total_cache_read_tokens",
     "cache_write_tokens", "cached_tokens", "budget_tokens", "max_new_tokens", "min_new_tokens",
     "min_tokens", "num_tokens", "context_tokens", "maxTokens", "maxNewTokens", "cacheReadTokens"],
)
def test_token_count_names_are_not_secret(name):
    from plaibook.config import is_secret_name

    assert not is_secret_name(name)


@pytest.mark.parametrize(
    "name",
    ["SSHKey", "AWSSecretKey", "github_key", "ssh-key", "githubKey",
     "githubTokenValue", "dbPassword", "myApiKey", "githubAccessToken", "tokenValue", "AUTHTOKEN",
     "api-key", "github.token", "my-token", "private.key",
     "auth-header",
     "aws_access_key_id", "ssh_passphrase", "authorization", "auth_header", "github_token_file", "token_value",
     "session_id", "cookie", "GITLAB_TOKEN", "SSHKEY", "githubSSHKEY", "GITHUBTOKEN", "GITHUBTOKENS",
     "GITLABTOKENVALUE", "DEPLOYAUTHHEADER", "github_tokens", "refresh_tokens", "tokens",
     "registry_read_tokens", "gitlab_write_tokens", "nomax_tokens", "github_tokens_max_tokens",
     "new_tokens", "github_new_tokens", "githubTokens", "GitHubTokens", "registryReadTokens"],
)
def test_more_secret_names_are_hidden_and_refused(vars_file, capsys, name):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text(f"{name}: s3cr3t\n", encoding="utf-8")
    assert main(["config", "list"]) == 0
    assert "s3cr3t" not in capsys.readouterr().out
    assert main(["config", "set", name, "x"]) == 2


@pytest.mark.parametrize("name", ["review_openai_max_completion_tokens", "review_output_base", "agent_family"])
def test_ordinary_names_are_shown(vars_file, capsys, name):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text(f"{name}: visible\n", encoding="utf-8")
    assert main(["config", "list"]) == 0
    assert f"{name}: visible" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["agent_family", "review_log_retention_days", "plai_skill"])
def test_add_refuses_single_value_settings(vars_file, capsys, name):
    assert main(["config", "add", name, "x"]) == 2
    assert "takes one value" in capsys.readouterr().err
    assert not vars_file.exists()


def test_a_symlinked_vars_file_stays_a_symlink(vars_file, tmp_path):
    real = tmp_path / "dotfiles" / "vars.yml"
    real.parent.mkdir()
    real.write_text("agent_family: claude\n", encoding="utf-8")
    vars_file.parent.mkdir(parents=True)
    vars_file.symlink_to(real)
    assert main(["config", "set", "agent_family", "openai"]) == 0
    assert vars_file.is_symlink()
    assert _read(real) == {"agent_family": "openai"}


def test_helpers():
    assert parse_value("14") == 14 and parse_value("true") is True and parse_value("x y") == "x y"
    with pytest.raises(ConfigError):
        parse_value("{a: 1}")
    hidden = masked_settings({"auth_token": "t", "list": [{"secret": 1}]})
    assert hidden == {"auth_token": HIDDEN, "list": [{"secret": HIDDEN}]}
    rendered = render({"use_sandbox": True, "post_results": None, "agent_family": [1, 2], "plai_skill": 0.5})
    assert rendered == "use_sandbox: true\npost_results: null\nagent_family: [1, 2]\nplai_skill: 0.5"


def test_list_quotes_strings_yaml_would_misread(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text(
        'agent_family: "true"\nplai_skill: "14"\nreview_output_base: "x: y"\nreview_extra_notes: plain\n'
        "review_explore_enabled: true\nreview_log_retention_days: 14\n",
        encoding="utf-8",
    )
    assert main(["config", "list"]) == 0
    out = capsys.readouterr().out
    for line in (
        'agent_family: "true"',
        'plai_skill: "14"',
        'review_output_base: "x: y"',
        "review_extra_notes: plain",
        "review_explore_enabled: true",
        "review_log_retention_days: 14",
    ):
        assert line in out


def test_list_items_compare_by_type(vars_file):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text("review_neutralization_org_patterns: [true]\n", encoding="utf-8")
    assert main(["config", "add", "review_neutralization_org_patterns", "1"]) == 0
    assert _read(vars_file)["review_neutralization_org_patterns"] == [True, 1]
    assert main(["config", "remove", "review_neutralization_org_patterns", "1"]) == 0
    assert _read(vars_file)["review_neutralization_org_patterns"] == [True]


def test_remove_never_echoes_the_value(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text("review_neutralization_org_patterns: [s3cr3t]\n", encoding="utf-8")
    assert main(["config", "remove", "review_neutralization_org_patterns", "s3cr3t"]) == 0
    assert main(["config", "remove", "review_neutralization_org_patterns", "s3cr3t"]) == 0
    assert main(["config", "add", "review_neutralization_org_patterns", "other"]) == 0
    assert main(["config", "add", "review_neutralization_org_patterns", "other"]) == 0
    assert "s3cr3t" not in capsys.readouterr().out


def test_remove_takes_out_one_item(vars_file):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text("review_neutralization_org_patterns: [a, b, a]\n", encoding="utf-8")
    assert main(["config", "remove", "review_neutralization_org_patterns", "a"]) == 0
    assert _read(vars_file)["review_neutralization_org_patterns"] == ["b", "a"]


def test_unknown_settings_are_listed_with_the_value_hidden(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text(
        "my_custom_thing: a\nreview_custom_header: b\nreview_output_base: shown\n", encoding="utf-8"
    )
    assert main(["config", "list"]) == 0
    out = capsys.readouterr().out
    assert f"my_custom_thing: {HIDDEN_UNKNOWN}" in out
    assert f"review_custom_header: {HIDDEN_UNKNOWN}" in out
    assert "review_output_base: shown" in out


def test_a_key_with_control_characters_is_escaped(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text('"evil\\e]52;c;aGk=\\a": 1\n', encoding="utf-8")
    assert main(["config", "list"]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out
    assert '"evil\\u001b]52;c;aGk=\\u0007"' in out


@pytest.mark.parametrize("value", ['""', "''", '"  "'])
def test_set_and_add_refuse_an_empty_string(vars_file, capsys, value):
    assert main(["config", "set", "review_extra_notes", value]) == 2
    assert main(["config", "add", "review_neutralization_org_patterns", value]) == 2
    assert not vars_file.exists()


def test_a_bad_value_is_not_echoed_in_the_error(vars_file, capsys):
    assert main(["config", "set", "review_extra_notes", "[unclosed s3cr3t"]) == 2
    assert "s3cr3t" not in capsys.readouterr().err


def test_set_and_add_refuse_settings_plaibook_does_not_define(vars_file, capsys):
    assert main(["config", "set", "review_custom_header", "x"]) == 2
    assert main(["config", "add", "my_list", "x"]) == 2
    assert "not a plaibook setting" in capsys.readouterr().err
    assert not vars_file.exists()


def test_a_broken_settings_list_is_an_error_not_a_silent_fallback(vars_file, monkeypatch, tmp_path, capsys):
    from plaibook import operator_config

    root = tmp_path / "tree"
    (root / "roles" / "review" / "defaults").mkdir(parents=True)
    (root / "roles" / "review" / "defaults" / "main.yml").write_text("a: [\n", encoding="utf-8")
    (root / "review.yml").write_text("- hosts: localhost\n", encoding="utf-8")
    monkeypatch.setattr("plaibook.playbook.find_playbook_root", lambda *a, **k: root)
    operator_config.declared_settings.cache_clear()
    try:
        assert main(["config", "set", "agent_family", "openai"]) == 2
        assert "settings list" in capsys.readouterr().err
    finally:
        operator_config.declared_settings.cache_clear()


def test_a_rejected_agent_family_is_not_echoed(vars_file, capsys):
    assert main(["config", "set", "agent_family", "sk-NOTAPROVIDER"]) == 2
    assert "sk-NOTAPROVIDER" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("defaults", "review"),
    [("- a\n- b\n", "- hosts: localhost\n"), ("a: 1\n", "hosts: localhost\n")],
)
def test_a_settings_list_of_the_wrong_shape_is_an_error(vars_file, monkeypatch, tmp_path, capsys, defaults, review):
    from plaibook import operator_config

    root = tmp_path / "tree"
    (root / "roles" / "review" / "defaults").mkdir(parents=True)
    (root / "roles" / "review" / "defaults" / "main.yml").write_text(defaults, encoding="utf-8")
    (root / "review.yml").write_text(review, encoding="utf-8")
    monkeypatch.setattr("plaibook.playbook.find_playbook_root", lambda *a, **k: root)
    operator_config.declared_settings.cache_clear()
    try:
        assert main(["config", "set", "agent_family", "openai"]) == 2
        assert "settings list" in capsys.readouterr().err
    finally:
        operator_config.declared_settings.cache_clear()


def test_concurrent_changes_are_not_lost(vars_file):
    import threading

    from plaibook import operator_config

    names = ["review_extra_notes", "review_output_base", "agent_family", "review_log_retention_days"]
    values = ["note", "/tmp/out", "openai", "9"]
    errors = []

    def change(key, value):
        try:
            operator_config.set_value(key, value)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=change, args=pair) for pair in zip(names, values)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert set(_read(vars_file)) == set(names)
