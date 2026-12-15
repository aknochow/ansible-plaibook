# -*- coding: utf-8 -*-
"""plai prune: what it lists, what --yes removes, and what it never touches."""

from __future__ import annotations

import fcntl
import json
import os
import time
from pathlib import Path

import pytest

from plaibook import prune
from plaibook.cli import main

NOW = time.time()
DAY = 86400
OLD = NOW - 30 * DAY
RECENT = NOW - 60  # one minute ago: inside the playbook timeout and the retention window


def _file(path: Path, mtime: float, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def _tree(path: Path, mtime: float) -> Path:
    _file(path / "a" / "file", mtime)
    for item in (path / "a", path):
        os.utime(item, (mtime, mtime))
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.delenv("ANSIBLE_REVIEW_RUN_LEDGER_DIR", raising=False)
    return home


def _cache(home: Path) -> Path:
    return home / ".cache" / "ansible-plaibook"


def _plan(cache: Path, days: int = 14) -> prune.Plan:
    return prune.plan_cache(cache, retention_days=days, scratch_seconds=3600, now=NOW)


def _kinds(plan: prune.Plan) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for item in plan.remove:
        out.setdefault(item.kind, set()).add(item.path.name)
    return out


def test_cache_plan_groups_old_files_by_kind(home):
    cache = _cache(home)
    _tree(cache / "tmp" / "run-OLD-abc", OLD)
    _tree(cache / "tmp" / "run-NEW-abc", RECENT)
    _file(cache / "tmp" / "plaibook-task-failures-old1", OLD)
    _file(cache / "tmp" / "plaibook-task-failures-new1", RECENT)
    _tree(cache / "ee-runs" / "OldRun", OLD)
    _tree(cache / "debug_prompts" / "old-target", OLD)
    _file(cache / "last_run.AAAAAAAAAAAAAAAA.json", OLD)
    _file(cache / "last_run.BBBBBBBBBBBBBBBB.json", RECENT)
    _file(cache / "last_run.json", OLD)
    _file(cache / "diff.full.AAAAAAAAAAAAAAAA.patch", OLD)
    _tree(cache / "collections", OLD)
    _file(cache / "ledger" / "host.jsonl", OLD)
    _file(cache / "review-runs.lock", OLD)
    plan = _plan(cache)
    assert _kinds(plan) == {
        "scratch": {"run-OLD-abc", "OldRun"},
        "logs": {"plaibook-task-failures-old1", "old-target", "diff.full.AAAAAAAAAAAAAAAA.patch"},
        "last_run": {"last_run.AAAAAAAAAAAAAAAA.json"},
    }
    assert plan.total() > 0


def test_a_directory_with_one_new_file_is_not_old(home):
    cache = _cache(home)
    run = _tree(cache / "tmp" / "run-MIX-abc", OLD)
    _file(run / "a" / "fresh", RECENT)
    os.utime(run, (OLD, OLD))
    assert _plan(cache).remove == []


def test_zero_retention_keeps_logs_but_not_leaked_scratch(home):
    cache = _cache(home)
    _tree(cache / "tmp" / "run-OLD-abc", OLD)
    _file(cache / "last_run.AAAAAAAAAAAAAAAA.json", OLD)
    assert _kinds(_plan(cache, days=0)) == {"scratch": {"run-OLD-abc"}}


def test_worktrees_are_never_removed(home, tmp_path):
    cache = _cache(home)
    orphan = cache / "worktree-orphan"
    _file(orphan / ".git", OLD, f"gitdir: {tmp_path / 'gone' / '.git' / 'worktrees' / 'x'}\n")
    registered_gitdir = tmp_path / "repo" / ".git" / "worktrees" / "y"
    registered_gitdir.mkdir(parents=True)
    _file(cache / "worktree-registered" / ".git", OLD, f"gitdir: {registered_gitdir}\n")
    (cache / "worktree-clone" / ".git").mkdir(parents=True)
    plan = _plan(cache)
    assert plan.remove == []
    kept = {item.path.name: item.note for item in plan.kept}
    assert set(kept) == {"worktree-orphan", "worktree-registered", "worktree-clone"}
    assert "no longer exists" in kept["worktree-orphan"] and "uncommitted" in kept["worktree-orphan"]
    assert "still registered" in kept["worktree-registered"]
    assert "unpushed" in kept["worktree-clone"]


def test_a_worktree_whose_repository_cannot_be_checked_is_kept(home, tmp_path, monkeypatch):
    cache = _cache(home)
    gitdir = tmp_path / "repo" / ".git" / "worktrees" / "z"
    _file(cache / "worktree-unknown" / ".git", OLD, f"gitdir: {gitdir}\n")
    real_stat = prune.os.stat

    def denied(path, *args, **kwargs):
        if str(path) == str(gitdir):
            raise PermissionError(13, "Permission denied", str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(prune.os, "stat", denied)
    plan = _plan(cache)
    assert plan.remove == []
    assert "cannot check" in {item.path.name: item.note for item in plan.kept}["worktree-unknown"]


def test_a_worktree_whose_repository_path_became_a_file_is_reported_gone(home, tmp_path):
    cache = _cache(home)
    _file(tmp_path / "recloned", OLD, "not a directory")
    _file(cache / "worktree-stale" / ".git", OLD, f"gitdir: {tmp_path / 'recloned' / '.git' / 'worktrees' / 's'}\n")
    plan = _plan(cache)
    assert plan.remove == []
    assert "no longer exists" in {item.path.name: item.note for item in plan.kept}["worktree-stale"]


def test_an_older_than_past_the_earliest_date_is_a_planning_error(home):
    plan = prune.plan_reports(home / "reviews", older_than_days=10**9, now=time.time())
    assert plan.remove == [] and "earliest date" in plan.errors[0]


def test_symlinks_are_never_followed(home, tmp_path):
    cache = _cache(home)
    victim = _tree(tmp_path / "victim", OLD)
    (cache / "tmp").mkdir(parents=True)
    (cache / "tmp" / "run-LINK-abc").symlink_to(victim)
    (cache / "worktree-link").symlink_to(victim)
    assert _plan(cache).remove == []
    linked = tmp_path / "linked-cache"
    linked.symlink_to(cache)
    plan = _plan(linked)
    assert plan.remove == [] and plan.errors


def test_yes_removes_the_plan_and_keeps_everything_else(home):
    cache = _cache(home)
    _tree(cache / "tmp" / "run-OLD-abc", OLD)
    keep = _file(cache / "ledger" / "host.jsonl", OLD)
    collections = _tree(cache / "collections", OLD)
    assert main(["prune", "--yes"]) == 0
    assert not (cache / "tmp" / "run-OLD-abc").exists()
    assert keep.exists() and collections.exists()


def test_dry_run_changes_nothing(home, capsys):
    cache = _cache(home)
    run = _tree(cache / "tmp" / "run-OLD-abc", OLD)
    assert main(["prune"]) == 0
    out = capsys.readouterr().out
    assert "Would remove" in out and "Leaked clones" in out and "--yes" in out
    assert run.exists()


def test_yes_refuses_while_a_review_holds_the_run_lock(home, capsys):
    cache = _cache(home)
    run = _tree(cache / "tmp" / "run-OLD-abc", OLD)
    fd = os.open(cache / "review-runs.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        assert main(["prune", "--yes"]) == 1
    finally:
        os.close(fd)
    assert "review is running" in capsys.readouterr().err
    assert run.exists()


def test_reports_need_both_flags(home, capsys):
    assert main(["prune", "--reports"]) == 2
    assert main(["prune", "--older-than", "30d"]) == 2


@pytest.mark.parametrize(("text", "days"), [("30", 30), ("30d", 30), ("4w", 28), (" 7D ", 7)])
def test_parse_age(text, days):
    assert prune.parse_age(text) == days


@pytest.mark.parametrize("text", ["0", "0d", "", "3m", "-1", "1.5"])
def test_parse_age_rejects(text):
    with pytest.raises(ValueError):
        prune.parse_age(text)


def test_old_reports_are_removed_with_a_ledger_record(home):
    reviews = home / ".local" / "share" / "ansible-plaibook" / "reviews"
    old = _tree(reviews / "org" / "repo" / "feat" / "x" / "2020-01-02-abc1234", NOW)
    new_name = time.strftime("%Y-%m-%d", time.gmtime(NOW)) + "-def5678"
    new = _tree(reviews / "org" / "repo" / "main" / new_name, NOW)
    other = _tree(reviews / "org" / "repo" / "notes", NOW)
    assert main(["prune", "--reports", "--older-than", "30d", "--yes"]) == 0
    assert not old.exists() and new.exists() and other.exists()
    ledger = list((home / ".local" / "share" / "ansible-plaibook" / "ledger").glob("*.jsonl"))
    records = [json.loads(line) for line in ledger[0].read_text(encoding="utf-8").splitlines()]
    assert [(r["event"], r["path"]) for r in records] == [("pruned", str(old))]


def test_reports_are_kept_when_the_ledger_directory_is_a_symlink(home, tmp_path, capsys):
    data = home / ".local" / "share" / "ansible-plaibook"
    old = _tree(data / "reviews" / "org" / "repo" / "main" / "2020-01-02-abc1234", NOW)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (data / "ledger").symlink_to(elsewhere)
    assert main(["prune", "--reports", "--older-than", "30d", "--yes"]) == 1
    assert old.exists()
    assert list(elsewhere.iterdir()) == []
    assert "symlink" in capsys.readouterr().err


def test_reports_are_kept_when_the_ledger_file_is_a_symlink(home, tmp_path):
    data = home / ".local" / "share" / "ansible-plaibook"
    old = _tree(data / "reviews" / "org" / "repo" / "main" / "2020-01-02-abc1234", NOW)
    (data / "ledger").mkdir(parents=True)
    victim = _file(tmp_path / "victim.jsonl", NOW, "")
    (data / "ledger" / f"{prune.ledger_host()}.jsonl").symlink_to(victim)
    assert main(["prune", "--reports", "--older-than", "30d", "--yes"]) == 1
    assert old.exists()
    assert victim.read_text(encoding="utf-8") == ""


def test_a_ledger_record_never_follows_a_symlinked_directory(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    ledger = tmp_path / "ledger"
    ledger.symlink_to(target)
    with pytest.raises(OSError):
        prune._ledger_record(ledger, "host", prune.Item("reports", tmp_path / "r", 1, ""))
    assert list(target.iterdir()) == []


def test_migrate_moves_reports_and_merges_the_ledger(home):
    legacy = home / "reviews"
    target = legacy / "org" / "repo" / "main" / "2026-01-02-abc1234"
    _file(target / "findings.md", OLD, "report")
    _file(
        target / "summary.json",
        OLD,
        json.dumps({"verdict": "READY_FOR_HUMAN_REVIEW", "findings_path": str(target / "findings.md")}),
    )
    data = home / ".local" / "share" / "ansible-plaibook"
    clash = _file(legacy / "org" / "repo" / "main" / "2026-01-01-0000000" / "findings.md", OLD, "old")
    _file(data / "reviews" / "org" / "repo" / "main" / "2026-01-01-0000000" / "findings.md", NOW, "new")
    _file(_cache(home) / "ledger" / "host.jsonl", OLD, '{"run_id": "old"}\n')
    _file(data / "ledger" / "host.jsonl", NOW, '{"run_id": "new"}\n')

    assert main(["prune", "--migrate"]) == 0
    assert (target / "findings.md").exists()

    assert main(["prune", "--migrate", "--yes"]) == 0
    moved = data / "reviews" / "org" / "repo" / "main" / "2026-01-02-abc1234"
    assert (moved / "findings.md").read_text(encoding="utf-8") == "report"
    summary = json.loads((moved / "summary.json").read_text(encoding="utf-8"))
    assert summary["findings_path"] == str(moved / "findings.md")
    assert not target.exists()
    assert clash.read_text(encoding="utf-8") == "old"
    ledger = (data / "ledger" / "host.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["run_id"] for line in ledger] == ["old", "new"]
    assert not (_cache(home) / "ledger" / "host.jsonl").exists()


def test_migrate_never_writes_through_a_symlinked_directory(home, tmp_path, capsys):
    legacy = home / "reviews"
    target = legacy / "org" / "repo" / "main" / "2026-01-02-abc1234"
    _file(target / "findings.md", OLD, "report")
    data = home / ".local" / "share" / "ansible-plaibook"
    outside = tmp_path / "outside"
    outside.mkdir()
    (data / "reviews" / "org").mkdir(parents=True)
    (data / "reviews" / "org" / "repo").symlink_to(outside)
    _file(_cache(home) / "ledger" / "host.jsonl", OLD, '{"run_id": "old"}\n')
    other = tmp_path / "other-ledger"
    other.mkdir()
    (data / "ledger").symlink_to(other)

    assert main(["prune", "--migrate", "--yes"]) == 1
    assert (target / "findings.md").read_text(encoding="utf-8") == "report"
    assert list(outside.iterdir()) == []
    assert list(other.iterdir()) == []
    assert (_cache(home) / "ledger" / "host.jsonl").exists()
    assert "symlink" in capsys.readouterr().err


def test_migrate_moves_only_files_inside_review_directories(home, capsys):
    legacy = home / "reviews"
    report = _file(legacy / "org" / "repo" / "main" / "2026-01-02-abc1234" / "findings.md", OLD, "report")
    mine = _file(legacy / "taxes" / "2025.pdf", OLD, "not plaibook's")
    loose = _file(legacy / "org" / "notes.md", OLD, "not a review")
    assert main(["prune", "--migrate", "--yes"]) == 0
    data = home / ".local" / "share" / "ansible-plaibook" / "reviews"
    assert (data / "org" / "repo" / "main" / "2026-01-02-abc1234" / "findings.md").exists()
    assert not report.exists()
    assert mine.read_text(encoding="utf-8") == "not plaibook's" and loose.exists()
    assert not (data / "taxes").exists()
    assert "Left in place (not inside a review directory" in capsys.readouterr().out


def test_migrate_removes_only_the_directories_it_emptied(home):
    legacy = home / "reviews"
    _file(legacy / "org" / "repo" / "main" / "2026-01-02-abc1234" / "findings.md", OLD, "report")
    (legacy / "drafts" / "empty").mkdir(parents=True)
    (legacy / "org" / "kept-empty").mkdir()
    assert main(["prune", "--migrate", "--yes"]) == 0
    assert not (legacy / "org" / "repo").exists()
    assert (legacy / "drafts" / "empty").is_dir() and (legacy / "org" / "kept-empty").is_dir()


def test_migrated_report_directories_are_private(home):
    _file(home / "reviews" / "org" / "repo" / "main" / "2026-01-02-abc1234" / "findings.md", OLD, "report")
    assert main(["prune", "--migrate", "--yes"]) == 0
    data = home / ".local" / "share" / "ansible-plaibook" / "reviews"
    review = data / "org" / "repo" / "main" / "2026-01-02-abc1234"
    for directory in (data / "org", data / "org" / "repo", review.parent, review):
        assert directory.stat().st_mode & 0o077 == 0, directory


def test_planning_errors_fail_the_exit_status(home, tmp_path, capsys):
    real = tmp_path / "real-reviews"
    real.mkdir()
    reviews = home / ".local" / "share" / "ansible-plaibook" / "reviews"
    reviews.parent.mkdir(parents=True)
    reviews.symlink_to(real)
    assert main(["prune", "--reports", "--older-than", "30d", "--yes"]) == 1
    assert "symlink" in capsys.readouterr().err


def test_a_busy_lock_is_reported_before_any_removing_line(home, capsys):
    cache = _cache(home)
    _tree(cache / "tmp" / "run-OLD-abc", OLD)
    fd = os.open(cache / "review-runs.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        assert main(["prune", "--yes"]) == 1
    finally:
        os.close(fd)
    assert "Removing" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("env", "hostname", "expected"),
    [
        ({"ANSIBLE_REVIEW_RUN_LEDGER_HOST": "Shared Box"}, "ignored", "shared-box"),
        ({}, "Laptop.example.com", "laptop"),
        ({}, "café", "caf-"),
        ({}, "", "localhost"),
        ({"ANSIBLE_REVIEW_RUN_LEDGER_HOST": " box "}, "ignored", "-box-"),
    ],
)
def test_ledger_host_follows_the_playbook_rule(monkeypatch, env, hostname, expected):
    monkeypatch.setattr(prune.socket, "gethostname", lambda: hostname)
    assert prune.ledger_host(env) == expected


def test_a_configured_ledger_host_wins(monkeypatch):
    monkeypatch.setattr(prune.socket, "gethostname", lambda: "laptop")
    env = {"ANSIBLE_REVIEW_RUN_LEDGER_HOST": "from-env"}
    assert prune.ledger_host(env, configured="Shared Box") == "shared-box"
    assert prune.ledger_host(env, configured="") == "from-env"


def test_report_prune_records_go_to_the_configured_ledger_host(home):
    data = home / ".local" / "share" / "ansible-plaibook"
    _tree(data / "reviews" / "org" / "repo" / "main" / "2020-01-02-abc1234", NOW)
    config = home / ".config" / "ansible-plaibook"
    config.mkdir(parents=True)
    (config / "vars.yml").write_text("review_run_ledger_host: team-box\n", encoding="utf-8")
    assert main(["prune", "--reports", "--older-than", "30d", "--yes"]) == 0
    assert [path.name for path in (data / "ledger").iterdir()] == ["team-box.jsonl"]


def test_an_unreadable_directory_is_a_planning_error(home, monkeypatch):
    cache = _cache(home)
    (cache / "tmp").mkdir(parents=True)
    real_scandir = prune.os.scandir

    def denied(path):
        if str(path) == str(cache / "tmp"):
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(prune.os, "scandir", denied)
    plan = _plan(cache)
    assert any("cannot read" in message for message in plan.errors)


def test_a_partly_unreadable_tree_is_never_old(tmp_path, monkeypatch):
    tree = _tree(tmp_path / "scratch", OLD)
    real_walk = prune.os.walk

    def walk(path, *args, onerror=None, **kwargs):
        if onerror is not None:
            onerror(PermissionError(13, "Permission denied", str(tree / "locked")))
        yield from real_walk(path, *args, **kwargs)

    monkeypatch.setattr(prune.os, "walk", walk)
    assert prune._newest_mtime(tree) > OLD


def test_migrate_refuses_a_custom_output_base(home, tmp_path, capsys):
    config = home / ".config" / "ansible-plaibook"
    config.mkdir(parents=True)
    (config / "vars.yml").write_text(f"review_output_base: {tmp_path / 'mine'}\n", encoding="utf-8")
    assert main(["prune", "--migrate"]) == 2
    assert "Move them by hand" in capsys.readouterr().err


def test_human_size():
    assert prune.human_size(512) == "512 B"
    assert prune.human_size(2048) == "2.0 KB"
    assert prune.human_size(3 * 1024**3) == "3.0 GB"
