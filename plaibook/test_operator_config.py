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
        ("agent_family", "cursor", "removed"),
        ("agent_family", "nope", "unknown provider"),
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
    assert main(["config", "add", "tags", "a"]) == 0
    assert main(["config", "add", "tags", "b"]) == 0
    assert main(["config", "add", "tags", "a"]) == 0
    assert "Nothing changed" in capsys.readouterr().out
    assert _read(vars_file)["tags"] == ["a", "b"]
    assert main(["config", "remove", "tags", "a"]) == 0
    assert _read(vars_file)["tags"] == ["b"]
    assert main(["config", "remove", "tags"]) == 0
    assert "tags" not in _read(vars_file)
    assert main(["config", "remove", "tags"]) == 0
    assert "not set" in capsys.readouterr().out


def test_add_refuses_a_scalar_setting(vars_file, capsys):
    assert main(["config", "set", "review_label", "one"]) == 0
    assert main(["config", "add", "review_label", "x"]) == 2
    assert "not a list" in capsys.readouterr().err
    assert main(["config", "remove", "review_label", "one"]) == 2


def test_list_never_prints_a_secret_value(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text(
        "agent_family: openai\nopenai_api_key: sk-SECRET\nreview_nested:\n  password: hunter2\n  ok: 1\n",
        encoding="utf-8",
    )
    assert main(["config", "list"]) == 0
    out = capsys.readouterr().out
    assert "sk-SECRET" not in out and "hunter2" not in out
    assert "agent_family: openai" in out and "openai_api_key: " + HIDDEN_UNKNOWN in out
    assert "review_nested: {ok: 1, password:" in out


def test_a_broken_file_is_reported(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text("a: [\n", encoding="utf-8")
    assert main(["config", "list"]) == 2
    assert "cannot parse" in capsys.readouterr().err


@pytest.mark.parametrize(
    "name",
    ["githubTokenValue", "dbPassword", "myApiKey", "githubAccessToken", "tokenValue", "AUTHTOKEN",
     "api-key", "github.token", "my-token", "private.key",
     "auth-header",
     "aws_access_key_id", "ssh_passphrase", "authorization", "auth_header", "github_token_file", "token_value",
     "session_id", "cookie", "GITLAB_TOKEN"],
)
def test_more_secret_names_are_hidden_and_refused(vars_file, capsys, name):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text(f"{name}: s3cr3t\n", encoding="utf-8")
    assert main(["config", "list"]) == 0
    assert "s3cr3t" not in capsys.readouterr().out
    assert main(["config", "set", name, "x"]) == 2


@pytest.mark.parametrize("name", ["review_openai_max_completion_tokens", "review_author", "agent_family"])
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
    rendered = render({"review_a": True, "review_b": None, "review_c": [1, 2], "review_d": 0.5})
    assert rendered == "review_a: true\nreview_b: null\nreview_c: [1, 2]\nreview_d: 0.5"


def test_list_quotes_strings_yaml_would_misread(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text(
        'review_a: "true"\nreview_b: "14"\nreview_c: "x: y"\nreview_d: plain\nreview_e: true\nreview_f: 14\n',
        encoding="utf-8",
    )
    assert main(["config", "list"]) == 0
    out = capsys.readouterr().out
    for line in ('review_a: "true"', 'review_b: "14"', 'review_c: "x: y"', "review_d: plain", "review_e: true"):
        assert line in out


def test_list_items_compare_by_type(vars_file):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text("items: [true]\n", encoding="utf-8")
    assert main(["config", "add", "items", "1"]) == 0
    assert _read(vars_file)["items"] == [True, 1]
    assert main(["config", "remove", "items", "1"]) == 0
    assert _read(vars_file)["items"] == [True]


def test_remove_never_echoes_the_value(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text("items: [s3cr3t]\n", encoding="utf-8")
    assert main(["config", "remove", "items", "s3cr3t"]) == 0
    assert main(["config", "remove", "items", "s3cr3t"]) == 0
    assert main(["config", "add", "items", "other"]) == 0
    assert main(["config", "add", "items", "other"]) == 0
    assert "s3cr3t" not in capsys.readouterr().out


def test_remove_takes_out_one_item(vars_file):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text("items: [a, b, a]\n", encoding="utf-8")
    assert main(["config", "remove", "items", "a"]) == 0
    assert _read(vars_file)["items"] == ["b", "a"]


def test_unknown_settings_are_listed_with_the_value_hidden(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text("my_custom_thing: visible-or-not\nreview_label: shown\n", encoding="utf-8")
    assert main(["config", "list"]) == 0
    out = capsys.readouterr().out
    assert "visible-or-not" not in out
    assert f"my_custom_thing: {HIDDEN_UNKNOWN}" in out and "review_label: shown" in out


def test_a_key_with_control_characters_is_escaped(vars_file, capsys):
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text('"evil\\e]52;c;aGk=\\a": 1\n', encoding="utf-8")
    assert main(["config", "list"]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out
    assert '"evil\\u001b]52;c;aGk=\\u0007"' in out


@pytest.mark.parametrize("value", ['""', "''", '"  "'])
def test_set_and_add_refuse_an_empty_string(vars_file, capsys, value):
    assert main(["config", "set", "review_label", value]) == 2
    assert main(["config", "add", "review_labels", value]) == 2
    assert not vars_file.exists()
