# -*- coding: utf-8 -*-
"""Opt-in review skill install for the agent CLIs found on this machine."""

from __future__ import annotations

import io
import json
import os
import re
import time
from argparse import Namespace
from pathlib import Path

import pytest
import yaml

from plaibook import skill
from plaibook.skill import (
    ADOPT,
    CURRENT,
    ERROR,
    INSTALLED,
    LEFTOVER,
    LOCATIONS,
    MANIFEST_NAME,
    MIGRATED,
    MISSING,
    OLD_COPY,
    SHARED,
    STALE,
    UPDATED,
    USER_OWNED,
    detected_locations,
    skill_dir,
    skill_version,
    sync_skill,
)

BODY = b'---\nname: plai\nversion: "0.1.33"\n---\nnew\n'
REF = b"# Output\n\nfields\n"
SOURCE = {"SKILL.md": BODY, "references/output.md": REF}
_BY_KEY = {location.key: location for location in LOCATIONS}
REPO_SKILL = Path(__file__).resolve().parent.parent / ".agents" / "skills" / "plai"


@pytest.fixture
def bundled(tmp_path, monkeypatch):
    source = tmp_path / "share" / "skills" / "plai"
    for name, data in SOURCE.items():
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_bytes(data)
    monkeypatch.setattr(skill, "bundled_skill_dir", lambda: source)
    return source


@pytest.fixture
def home(tmp_path, monkeypatch, bundled):
    monkeypatch.setattr(skill.shutil, "which", lambda name: None)
    root = tmp_path / "home"
    root.mkdir()
    return root


def _states(results):
    return {item.key: item.state for item in results}


def _all_states(results):
    return [(item.key, item.path.name, item.state) for item in results]


def _plant(copy, files):
    for name, data in files.items():
        (copy / name).parent.mkdir(parents=True, exist_ok=True)
        (copy / name).write_bytes(data)
    hashes = {name: skill._sha256(data) for name, data in files.items()}
    (copy / MANIFEST_NAME).write_text(json.dumps({"version": "0.1.0", "files": hashes}))


def _plant_old(copy, body=b"old skill\n"):
    """A copy the previous plai wrote: SKILL.md only, single-hash manifest."""
    copy.mkdir(parents=True, exist_ok=True)
    (copy / "SKILL.md").write_bytes(body)
    (copy / MANIFEST_NAME).write_text(json.dumps({"sha256": skill._sha256(body), "version": "0.1.30"}))


def _files(copy):
    return {
        path.relative_to(copy).as_posix(): path.read_bytes()
        for path in copy.rglob("*")
        if path.is_file() and path.name != MANIFEST_NAME
    }


def test_skill_version_requires_x_y_z():
    assert skill_version('version: "0.1.28"\n') == (0, 1, 28)
    assert skill_version("no version here\n") is None
    assert skill_version('version: "v0.1.28"\n') is None


def test_detects_a_cli_by_command_or_config_dir(home):
    assert detected_locations(home, which=lambda name: None) == []
    (home / ".claude").mkdir()
    found = detected_locations(home, which=lambda name: "/bin/agy" if name == "agy" else None)
    assert [location.key for location in found] == ["claude-code", "antigravity"]
    (home / ".config" / "opencode").mkdir(parents=True)
    assert "agents" in [location.key for location in detected_locations(home, which=lambda name: None)]


def test_installs_every_file_only_where_a_cli_is_found(home):
    (home / ".claude").mkdir()
    assert _states(sync_skill(home)) == {"claude-code": INSTALLED}
    copy = skill_dir(_BY_KEY["claude-code"], home)
    assert copy.name == "plai"
    assert _files(copy) == SOURCE
    manifest = json.loads((copy / MANIFEST_NAME).read_text())
    assert manifest["version"] == "0.1.33"
    assert manifest["files"] == {name: skill._sha256(data) for name, data in SOURCE.items()}
    assert not (home / ".agents").exists()
    assert not (home / ".gemini").exists()
    assert _states(sync_skill(home)) == {"claude-code": CURRENT}


def test_replaces_plais_own_copy_and_drops_files_the_install_no_longer_has(home):
    (home / ".claude").mkdir()
    copy = skill_dir(_BY_KEY["claude-code"], home)
    _plant(copy, {"SKILL.md": b'---\nversion: "0.2.0"\n---\nnewer\n', "references/gone.md": b"old\n"})
    assert _states(sync_skill(home, write=False)) == {"claude-code": STALE}
    assert _states(sync_skill(home)) == {"claude-code": UPDATED}
    assert _files(copy) == SOURCE
    assert [p.name for p in copy.parent.iterdir()] == ["plai"]


def test_a_dotfile_in_the_bundled_skill_is_not_installed(home, bundled):
    (home / ".claude").mkdir()
    (bundled / ".DS_Store").write_bytes(b"finder\n")
    sync_skill(home)
    copy = skill_dir(_BY_KEY["claude-code"], home)
    assert _files(copy) == SOURCE
    assert _states(sync_skill(home)) == {"claude-code": CURRENT}


def test_a_reference_change_alone_makes_plais_copy_stale(home, bundled):
    (home / ".claude").mkdir()
    sync_skill(home)
    (bundled / "references" / "output.md").write_bytes(b"# Output\n\nchanged\n")
    assert _states(sync_skill(home, write=False)) == {"claude-code": STALE}


@pytest.mark.parametrize(
    "edit",
    [
        lambda copy: (copy / "SKILL.md").write_bytes(b"hand edit\n"),
        lambda copy: (copy / "references" / "output.md").write_bytes(b"hand edit\n"),
        lambda copy: (copy / "references" / "mine.md").write_bytes(b"added by hand\n"),
        lambda copy: (copy / ".notes").write_bytes(b"hidden, added by hand\n"),
    ],
    ids=["skill-md", "reference", "added-file", "added-dotfile"],
)
def test_never_replaces_a_copy_edited_in_any_file(home, edit):
    (home / ".claude").mkdir()
    sync_skill(home)
    copy = skill_dir(_BY_KEY["claude-code"], home)
    edit(copy)
    before = _files(copy)
    result = sync_skill(home)[0]
    assert (result.state, result.detail) == (USER_OWNED, "edited since plai wrote it")
    assert _files(copy) == before

    (copy / MANIFEST_NAME).unlink()
    assert _states(sync_skill(home)) == {"claude-code": USER_OWNED}
    assert _files(copy) == before


def test_a_symlink_inside_a_copy_makes_it_the_users(home, tmp_path):
    (home / ".claude").mkdir()
    sync_skill(home)
    copy = skill_dir(_BY_KEY["claude-code"], home)
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_text("mine\n")
    (copy / "references" / "linked.md").symlink_to(elsewhere)
    result = sync_skill(home)[0]
    assert result.state == USER_OWNED
    assert "symlink" in result.detail
    assert elsewhere.read_text() == "mine\n"


def test_a_symlinked_manifest_makes_the_copy_the_users(home, tmp_path):
    (home / ".claude").mkdir()
    sync_skill(home)
    copy = skill_dir(_BY_KEY["claude-code"], home)
    manifest = copy / MANIFEST_NAME
    elsewhere = tmp_path / "manifest.json"
    elsewhere.write_bytes(manifest.read_bytes())
    manifest.unlink()
    manifest.symlink_to(elsewhere)
    result = sync_skill(home)[0]
    assert result.state == USER_OWNED
    assert "symlink" in result.detail
    assert manifest.is_symlink()


def test_adopts_an_identical_copy_with_no_manifest(home):
    (home / ".claude").mkdir()
    copy = skill_dir(_BY_KEY["claude-code"], home)
    for name, data in SOURCE.items():
        (copy / name).parent.mkdir(parents=True, exist_ok=True)
        (copy / name).write_bytes(data)
    assert _states(sync_skill(home, write=False)) == {"claude-code": ADOPT}
    assert _states(sync_skill(home)) == {"claude-code": INSTALLED}
    assert (copy / MANIFEST_NAME).is_file()


def test_an_interrupted_swap_keeps_the_old_copy_and_is_cleaned_up(home, monkeypatch):
    (home / ".claude").mkdir()
    copy = skill_dir(_BY_KEY["claude-code"], home)
    old = {"SKILL.md": b'---\nversion: "0.1.0"\n---\nold\n'}
    _plant(copy, old)
    real_rename = Path.rename

    def fail_on_swap_in(self, target):
        if Path(target) == copy and ".staging-" in self.name:
            raise OSError("disk full")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", fail_on_swap_in)
    result = sync_skill(home)[0]
    assert result.state == ERROR
    assert "disk full" in result.detail
    monkeypatch.setattr(Path, "rename", real_rename)

    # The old copy was moved aside before the failure and is put back.
    assert _files(copy) == old
    assert _states(sync_skill(home)) == {"claude-code": UPDATED}
    assert _files(copy) == SOURCE
    assert [p.name for p in copy.parent.iterdir() if p.name != "plai"] == []


def _age(path, seconds=3600):
    then = time.time() - seconds
    os.utime(path, (then, then))


def test_old_leftover_folders_plai_made_are_removed_on_the_next_sync(home):
    skills = home / ".claude" / "skills"
    (skills / ".plai.staging-abc" / "references").mkdir(parents=True)
    (skills / ".plai.staging-abc" / MANIFEST_NAME).write_text("{}")
    (skills / ".plai.retired-def").mkdir()
    _age(skills / ".plai.staging-abc")
    _age(skills / ".plai.retired-def")
    sync_skill(home)
    assert [p.name for p in skills.iterdir()] == ["plai"]


def test_a_leftover_name_without_plais_manifest_is_left_alone(home):
    skills = home / ".claude" / "skills"
    mine = skills / ".plai.retired-mine"
    mine.mkdir(parents=True)
    (mine / "notes.md").write_text("mine\n")
    _age(mine)
    sync_skill(home)
    assert (mine / "notes.md").read_text() == "mine\n"


def test_a_fresh_leftover_may_belong_to_a_running_sync_and_is_left_alone(home):
    skills = home / ".claude" / "skills"
    running = skills / ".plai.staging-running"
    running.mkdir(parents=True)
    (running / MANIFEST_NAME).write_text("{}")
    sync_skill(home)
    assert running.is_dir()


def test_leaves_a_symlinked_skill_alone(home, tmp_path):
    (home / ".claude" / "skills").mkdir(parents=True)
    checkout = tmp_path / "checkout" / "skill"
    checkout.mkdir(parents=True)
    (checkout / "SKILL.md").write_text("checkout copy\n")
    skill_dir(_BY_KEY["claude-code"], home).symlink_to(checkout, target_is_directory=True)
    result = sync_skill(home)[0]
    assert result.state == USER_OWNED
    assert "symlink" in result.detail
    assert (checkout / "SKILL.md").read_text() == "checkout copy\n"
    assert not (checkout / MANIFEST_NAME).exists()


def test_a_skills_dir_linked_to_another_location_says_whose_copy_it_reads(home):
    (home / ".claude" / "skills").mkdir(parents=True)
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".gemini" / "config" / "skills").symlink_to(home / ".claude" / "skills", target_is_directory=True)
    results = sync_skill(home)
    assert _states(results) == {"claude-code": INSTALLED, "antigravity": SHARED}
    assert results[1].detail == "reads Claude Code's copy (same folder)"
    out = io.StringIO()
    skill.print_results(results, stderr=out)
    assert "Antigravity (agy): shared" in out.getvalue()
    assert "reads Claude Code's copy" in out.getvalue()
    assert "skipped" not in out.getvalue()


def test_never_writes_through_a_skills_dir_linked_outside_the_known_locations(home, tmp_path):
    dotfiles = tmp_path / "dotfiles" / "skills"
    dotfiles.mkdir(parents=True)
    (home / ".claude").mkdir()
    (home / ".claude" / "skills").symlink_to(dotfiles, target_is_directory=True)
    result = sync_skill(home)[0]
    assert result.state == USER_OWNED
    assert "symlink" in result.detail
    assert list(dotfiles.iterdir()) == []


def test_writes_through_a_skills_dir_linked_to_another_location(home):
    (home / ".claude" / "skills").mkdir(parents=True)
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".gemini" / "config" / "skills").symlink_to(home / ".claude" / "skills", target_is_directory=True)
    location = _BY_KEY["antigravity"]
    assert _states(sync_skill(home, locations=[location])) == {"antigravity": INSTALLED}
    assert _files(home / ".claude" / "skills" / skill.SKILL_NAME) == SOURCE


def test_missing_bundled_skill_is_an_error_and_writes_nothing(home, monkeypatch):
    (home / ".claude").mkdir()
    monkeypatch.setattr(skill, "bundled_skill_dir", lambda: None)
    assert _states(sync_skill(home)) == {"bundled": ERROR}
    assert skill.sync_to_stderr(home, stderr=io.StringIO()) == 1
    assert not (home / ".claude" / "skills").exists()


# Migration from the old skill name


def test_plais_old_name_copy_is_removed_once_the_new_copy_is_in(home):
    (home / ".claude").mkdir()
    old = skill_dir(_BY_KEY["claude-code"], home, "ansible-plaibook-review")
    _plant_old(old)
    assert _all_states(sync_skill(home, write=False)) == [
        ("claude-code", "plai", MISSING),
        ("claude-code", "ansible-plaibook-review", OLD_COPY),
    ]
    assert old.is_dir()
    assert _all_states(sync_skill(home)) == [
        ("claude-code", "plai", INSTALLED),
        ("claude-code", "ansible-plaibook-review", MIGRATED),
    ]
    assert not old.exists()
    assert skill.sync_to_stderr(home, stderr=io.StringIO()) == 0


@pytest.mark.parametrize("kind", ["edited", "no-manifest", "symlink"])
def test_an_old_name_copy_plai_does_not_own_is_reported_and_kept(home, tmp_path, kind):
    (home / ".claude" / "skills").mkdir(parents=True)
    old = skill_dir(_BY_KEY["claude-code"], home, "ansible-plaibook-review")
    if kind == "symlink":
        checkout = tmp_path / "checkout"
        checkout.mkdir()
        (checkout / "SKILL.md").write_text("checkout\n")
        old.symlink_to(checkout, target_is_directory=True)
    else:
        _plant_old(old)
        if kind == "edited":
            (old / "SKILL.md").write_text("hand edit\n")
        else:
            (old / MANIFEST_NAME).unlink()
    results = sync_skill(home)
    assert _all_states(results) == [
        ("claude-code", "plai", INSTALLED),
        ("claude-code", "ansible-plaibook-review", LEFTOVER),
    ]
    assert "second skill" in results[1].detail
    assert old.is_dir()
    err = io.StringIO()
    assert skill.sync_to_stderr(home, stderr=err) == 1
    assert "leftover" in err.getvalue()


def test_old_name_copy_stays_while_the_new_copy_is_not_plais(home):
    (home / ".claude").mkdir()
    new = skill_dir(_BY_KEY["claude-code"], home)
    new.mkdir(parents=True)
    (new / "SKILL.md").write_text("the user's own plai skill\n")
    old = skill_dir(_BY_KEY["claude-code"], home, "ansible-plaibook-review")
    _plant_old(old)
    assert _all_states(sync_skill(home)) == [
        ("claude-code", "plai", USER_OWNED),
        ("claude-code", "ansible-plaibook-review", OLD_COPY),
    ]
    assert old.is_dir()


def test_stale_copies_include_an_old_name_copy(home):
    (home / ".claude").mkdir()
    sync_skill(home)
    _plant_old(skill_dir(_BY_KEY["claude-code"], home, "ansible-plaibook-review"))
    assert [item.state for item in skill.stale_copies(home)] == [OLD_COPY]


# Printing the skill


def test_read_topic_prints_the_bundled_files_byte_for_byte(bundled):
    assert skill.read_topic() == BODY.decode()
    for form in ("output", "output.md", "references/output.md"):
        assert skill.read_topic(form) == REF.decode()
    assert skill.topics() == [("output", "Output")]


@pytest.mark.parametrize("topic", ["nope", "../SKILL", "references/../../x", "Output", ""])
def test_read_topic_refuses_anything_but_a_listed_topic(bundled, topic):
    with pytest.raises(skill.SkillError):
        skill.read_topic(topic)


def test_the_repo_skill_lists_every_reference_and_no_topic_is_an_action():
    from plaibook.cli import SKILL_ACTIONS

    text = (REPO_SKILL / "SKILL.md").read_text(encoding="utf-8")
    listed = set(re.findall(r"`references/([a-z0-9-]+)\.md`", text))
    on_disk = {path.stem for path in (REPO_SKILL / "references").glob("*.md")}
    assert listed == on_disk
    assert on_disk.isdisjoint(SKILL_ACTIONS)
    assert re.search(r"(?m)^name: plai$", text)


def test_ask_defaults_to_yes_and_accepts_no(home):
    locations = [_BY_KEY["claude-code"]]
    assert skill.ask_to_enable(locations, home=home, stdin=io.StringIO("\n"), stderr=io.StringIO())
    assert not skill.ask_to_enable(locations, home=home, stdin=io.StringIO("n\n"), stderr=io.StringIO())
    assert not skill.ask_to_enable(locations, home=home, stdin=io.StringIO(""), stderr=io.StringIO())


def test_update_runs_the_sync_helper_isolated_from_the_working_directory(monkeypatch):
    from plaibook import cli

    seen = []

    class Done:
        returncode = 0

    monkeypatch.setattr(cli.subprocess, "run", lambda argv, **kwargs: seen.append(argv) or Done())
    cli._sync_review_skill_from_install()
    assert seen[0][1:3] == ["-I", "-c"]


def test_stale_check_reports_a_read_error(home, monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise OSError("denied")

    monkeypatch.setattr(skill, "sync_skill", boom)
    assert skill.stale_copies(home) == []
    assert "denied" in capsys.readouterr().err


def test_setting_reads_enabled_disabled_or_unset():
    assert skill.setting({"plai_skill": "enabled"}) == "enabled"
    assert skill.setting({"plai_skill": "Disabled"}) == "disabled"
    assert skill.setting({"plai_skill": "maybe"}) is None
    assert skill.setting({}) is None


# plai update and review


@pytest.fixture
def cli_home(home, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr("plaibook.cli.running_install_kind", lambda: "pipx")
    monkeypatch.setattr("plaibook.cli._interactive", lambda: False)
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))
    (home / ".claude").mkdir()
    return home


def _vars(tmp_path) -> dict:
    path = tmp_path / "config" / "ansible-plaibook" / "vars.yml"
    return (yaml.safe_load(path.read_text()) or {}) if path.is_file() else {}


def _update_args(**overrides) -> Namespace:
    values = {"check": False, "branch": None, "yes": True, "skill": None}
    values.update(overrides)
    return Namespace(**values)


def test_update_skill_enabled_saves_and_installs(cli_home, tmp_path, monkeypatch):
    from plaibook.cli import cmd_update

    monkeypatch.setattr("plaibook.cli._cmd_update_pipx", lambda args: pytest.fail("must not upgrade"))
    assert cmd_update(_update_args(skill="enabled")) == 0
    assert _vars(tmp_path)["plai_skill"] == "enabled"
    assert (skill_dir(_BY_KEY["claude-code"], cli_home) / "SKILL.md").read_bytes() == BODY


@pytest.mark.parametrize("kind", ["editable", "unknown"])
def test_update_skill_works_for_installs_update_refuses(cli_home, tmp_path, monkeypatch, kind):
    from plaibook.cli import cmd_update

    monkeypatch.setattr("plaibook.cli.running_install_kind", lambda: kind)
    assert cmd_update(_update_args(skill="disabled")) == 0
    assert _vars(tmp_path)["plai_skill"] == "disabled"


def test_update_skill_disabled_saves_and_leaves_copies(cli_home, tmp_path, monkeypatch):
    from plaibook.cli import cmd_update

    sync_skill(cli_home)
    monkeypatch.setattr("plaibook.cli._cmd_update_pipx", lambda args: pytest.fail("must not upgrade"))
    assert cmd_update(_update_args(skill="disabled")) == 0
    assert _vars(tmp_path)["plai_skill"] == "disabled"
    assert (skill_dir(_BY_KEY["claude-code"], cli_home) / "SKILL.md").is_file()


@pytest.mark.parametrize("value, synced", [("enabled", True), ("disabled", False), (None, False)])
def test_update_syncs_only_when_enabled(cli_home, monkeypatch, capsys, value, synced):
    from plaibook.cli import cmd_update
    from plaibook.config import save_vars

    if value:
        save_vars({"plai_skill": value})
    calls = []
    monkeypatch.setattr("plaibook.cli._cmd_update_pipx", lambda args: 0)
    monkeypatch.setattr("plaibook.cli._sync_review_skill_from_install", lambda: calls.append(1))
    assert cmd_update(_update_args()) == 0
    assert bool(calls) is synced
    assert f"plai skill: {value or 'not set'}" in capsys.readouterr().err


def test_update_does_not_sync_after_a_failed_upgrade(cli_home, monkeypatch):
    from plaibook.cli import cmd_update
    from plaibook.config import save_vars

    save_vars({"plai_skill": "enabled"})
    monkeypatch.setattr("plaibook.cli._cmd_update_pipx", lambda args: 2)
    monkeypatch.setattr("plaibook.cli._sync_review_skill_from_install", lambda: pytest.fail("upgrade failed"))
    assert cmd_update(_update_args()) == 2


def test_update_asks_once_on_a_terminal_and_saves_no(cli_home, tmp_path, monkeypatch):
    from plaibook.cli import cmd_update

    monkeypatch.setattr("plaibook.cli._interactive", lambda: True)
    monkeypatch.setattr("sys.stdin", io.StringIO("n\n"))
    monkeypatch.setattr("plaibook.cli._cmd_update_pipx", lambda args: 0)
    monkeypatch.setattr("plaibook.cli._sync_review_skill_from_install", lambda: pytest.fail("disabled"))
    assert cmd_update(_update_args()) == 0
    assert _vars(tmp_path)["plai_skill"] == "disabled"
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    assert cmd_update(_update_args()) == 0
    assert _vars(tmp_path)["plai_skill"] == "disabled"
    assert not (cli_home / ".claude" / "skills").exists()


def test_update_check_never_asks_or_writes(cli_home, tmp_path, monkeypatch):
    from plaibook.cli import cmd_update

    monkeypatch.setattr("plaibook.cli._interactive", lambda: True)
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    monkeypatch.setattr("plaibook.cli._cmd_update_pipx", lambda args: 0)
    assert cmd_update(_update_args(check=True)) == 0
    assert "plai_skill" not in _vars(tmp_path)
    assert not (cli_home / ".claude" / "skills").exists()


def test_first_interactive_review_asks_and_installs(cli_home, tmp_path, monkeypatch):
    from plaibook.cli import _skill_before_review

    monkeypatch.setattr("plaibook.cli._interactive", lambda: True)
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    _skill_before_review()
    assert _vars(tmp_path)["plai_skill"] == "enabled"
    assert (skill_dir(_BY_KEY["claude-code"], cli_home) / "SKILL.md").read_bytes() == BODY


def test_review_without_a_terminal_never_asks_or_writes(cli_home, tmp_path):
    from plaibook.cli import _skill_before_review

    _skill_before_review()
    assert "plai_skill" not in _vars(tmp_path)
    assert not (cli_home / ".claude" / "skills").exists()


def test_review_warns_about_a_stale_copy_without_rewriting_it(cli_home, capsys):
    from plaibook.cli import _skill_before_review
    from plaibook.config import save_vars

    save_vars({"plai_skill": "enabled"})
    copy = skill_dir(_BY_KEY["claude-code"], cli_home)
    old = {"SKILL.md": b'---\nversion: "0.1.30"\n---\nold\n'}
    _plant(copy, old)
    _skill_before_review()
    assert "Run plai skill install" in capsys.readouterr().err
    assert _files(copy) == old


# plai skill


def _skill_args(name=None, list_topics=False) -> Namespace:
    return Namespace(name=name, list_topics=list_topics)


def test_plai_skill_prints_skill_md_and_topics_on_stdout(cli_home, capsys):
    from plaibook.cli import main

    assert main(["skill"]) == 0
    assert capsys.readouterr().out == BODY.decode()
    assert main(["skill", "output"]) == 0
    assert capsys.readouterr().out == REF.decode()
    assert main(["skill", "--list"]) == 0
    assert capsys.readouterr().out == "output\tOutput\n"


def test_plai_skill_unknown_topic_lists_the_topics(cli_home, capsys):
    from plaibook.cli import main

    assert main(["skill", "nope"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "choose one of: output" in captured.err
    assert main(["skill", "--list", "output"]) == 2


def test_plai_skill_status_writes_nothing_and_names_the_shared_folder(cli_home, tmp_path, capsys):
    from plaibook.cli import main

    (cli_home / ".claude" / "skills").mkdir()
    (cli_home / ".gemini" / "config").mkdir(parents=True)
    (cli_home / ".gemini" / "config" / "skills").symlink_to(cli_home / ".claude" / "skills")
    assert main(["skill", "status"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("plai skill: not set")
    assert "Claude Code: missing" in out
    assert "Antigravity (agy): shared" in out
    assert "reads Claude Code's copy" in out
    assert list((cli_home / ".claude" / "skills").iterdir()) == []
    assert "plai_skill" not in _vars(tmp_path)


@pytest.mark.parametrize("argv", [["skill", "enable"], ["update", "--skill", "enabled"]])
def test_plai_skill_enable_and_its_update_alias_save_and_install(cli_home, tmp_path, monkeypatch, argv):
    from plaibook.cli import main

    monkeypatch.setattr("plaibook.cli._cmd_update_pipx", lambda args: pytest.fail("must not upgrade"))
    assert main(argv) == 0
    assert _vars(tmp_path)["plai_skill"] == "enabled"
    assert _files(skill_dir(_BY_KEY["claude-code"], cli_home)) == SOURCE


def test_plai_skill_disable_saves_and_leaves_copies(cli_home, tmp_path):
    from plaibook.cli import main

    sync_skill(cli_home)
    assert main(["skill", "disable"]) == 0
    assert _vars(tmp_path)["plai_skill"] == "disabled"
    assert (skill_dir(_BY_KEY["claude-code"], cli_home) / "SKILL.md").is_file()


def test_plai_skill_install_syncs_without_changing_the_setting(cli_home, tmp_path, capsys):
    from plaibook.cli import main
    from plaibook.config import save_vars

    save_vars({"plai_skill": "disabled"})
    old = skill_dir(_BY_KEY["claude-code"], cli_home, "ansible-plaibook-review")
    _plant_old(old)
    assert main(["skill", "install"]) == 0
    assert _files(skill_dir(_BY_KEY["claude-code"], cli_home)) == SOURCE
    assert not old.exists()
    assert _vars(tmp_path)["plai_skill"] == "disabled"
    err = capsys.readouterr().err
    assert "migrated" in err
    assert "plai skill enable" in err


def test_plai_skill_install_with_no_agent_cli_says_nothing_was_installed(cli_home, capsys):
    from plaibook.cli import main

    (cli_home / ".claude").rmdir()
    assert main(["skill", "install"]) == 0
    err = capsys.readouterr().err
    assert "no agent CLIs found; nothing installed" in err
    assert "every copy is in sync" not in err


def test_plai_skill_status_fails_when_the_settings_file_is_unreadable(cli_home, tmp_path, capsys):
    from plaibook.cli import main

    vars_file = tmp_path / "config" / "ansible-plaibook" / "vars.yml"
    vars_file.parent.mkdir(parents=True)
    vars_file.write_text("plai_skill: [unclosed\n")
    assert main(["skill", "status"]) == 1
    captured = capsys.readouterr()
    assert captured.out.startswith("plai skill: unknown")
    assert "not set" not in captured.out
    assert str(vars_file) in captured.err
