# -*- coding: utf-8 -*-
from __future__ import annotations

import base64
import re
import urllib.error
from pathlib import Path

import bump_collection_pins
import bump_ee_base
import bump_openshell_pins
import bump_provider_sdks
import github_signed_commit as signed
import pytest
import yaml

BASE = "a" * 40


class FakeApi:
    def __init__(self, branch_exists: bool = True, errors: list | None = None):
        self.branch_exists = branch_exists
        self.errors = errors
        self.calls: list[tuple[str, str, dict | None]] = []

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "GET":
            if not self.branch_exists:
                raise urllib.error.HTTPError(path, 404, "Not Found", {}, None)
            return {"object": {"sha": "old"}}
        if path == "/graphql":
            if self.errors:
                return {"errors": self.errors}
            return {"data": {"createCommitOnBranch": {"commit": {"oid": "c" * 40, "url": "u"}}}}
        return {}


def test_check_path_refuses_paths_outside_the_tree():
    assert signed.check_path("docs/x.md") == "docs/x.md"
    for bad in ("", "/etc/passwd", "../x", "a/../../x", "a\\b"):
        with pytest.raises(ValueError):
            signed.check_path(bad)


def test_file_changes_encode_additions_and_list_deletions(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_bytes(b"hello\n")
    changes = signed.file_changes(["docs/a.md", "gone.txt"], tmp_path)
    assert changes["additions"] == [{"path": "docs/a.md", "contents": base64.b64encode(b"hello\n").decode()}]
    assert changes["deletions"] == [{"path": "gone.txt"}]


def test_file_changes_refuse_a_directory_and_an_empty_list(tmp_path):
    (tmp_path / "docs").mkdir()
    with pytest.raises(ValueError, match="not a regular file"):
        signed.file_changes(["docs"], tmp_path)
    with pytest.raises(ValueError, match="no paths"):
        signed.file_changes([], tmp_path)


def test_file_changes_refuse_a_path_outside_the_allow_list(tmp_path):
    (tmp_path / "uv.lock").write_text("x", encoding="utf-8")
    (tmp_path / "evil.yml").write_text("x", encoding="utf-8")
    allowed = frozenset({"uv.lock"})
    assert [a["path"] for a in signed.file_changes(["uv.lock"], tmp_path, allowed)["additions"]] == ["uv.lock"]
    with pytest.raises(ValueError, match="not an allowed path"):
        signed.file_changes(["uv.lock", "evil.yml"], tmp_path, allowed)


def test_file_changes_refuse_a_missing_path_when_deletions_are_off(tmp_path):
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "pins.env").write_text("x", encoding="utf-8")
    changes = signed.file_changes([".github/pins.env"], tmp_path, delete=False)
    assert [a["path"] for a in changes["additions"]] == [".github/pins.env"]
    with pytest.raises(ValueError, match="deletions are refused"):
        signed.file_changes([".github/pins.env", "uv.lock"], tmp_path, delete=False)


def test_file_changes_refuse_a_symbolic_link(tmp_path):
    (tmp_path / "target").write_text("secret", encoding="utf-8")
    (tmp_path / "uv.lock").symlink_to(tmp_path / "target")
    with pytest.raises(ValueError, match="symbolic link"):
        signed.file_changes(["uv.lock"], tmp_path)


def test_main_reads_files_from_root_and_applies_the_allow_list(tmp_path, monkeypatch, capsys):
    (tmp_path / "uv.lock").write_text("x", encoding="utf-8")
    monkeypatch.setenv("GH_TOKEN", "t")
    seen = {}

    def fake_commit(request, repo, branch, base, headline, body, paths, root, allowed, delete):
        seen.update(root=root, allowed=allowed, paths=paths, delete=delete)
        return "c" * 40

    monkeypatch.setattr(signed, "signed_commit", fake_commit)
    argv = ["--repo", "o/r", "--branch", "b", "--base", BASE, "--headline", "h"]
    assert signed.main([*argv, "--root", str(tmp_path), "--allow", "uv.lock", "--no-delete", "uv.lock"]) == 0
    assert seen == {"root": tmp_path, "allowed": frozenset({"uv.lock"}), "paths": ["uv.lock"], "delete": False}
    assert signed.main([*argv, "uv.lock"]) == 0
    assert seen["allowed"] is None
    assert seen["delete"] is True


def test_signed_commit_resets_an_existing_branch_then_commits_on_base(tmp_path):
    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    api = FakeApi(branch_exists=True)
    oid = signed.signed_commit(api, "o/r", "chore/b", BASE, "subject", "body", ["f.txt"], tmp_path)
    assert oid == "c" * 40
    assert api.calls[1] == ("PATCH", "/repos/o/r/git/refs/heads/chore/b", {"sha": BASE, "force": True})
    method, path, body = api.calls[2]
    assert (method, path) == ("POST", "/graphql")
    data = body["variables"]["input"]
    assert data["expectedHeadOid"] == BASE
    assert data["branch"] == {"repositoryNameWithOwner": "o/r", "branchName": "chore/b"}
    assert data["message"] == {"headline": "subject", "body": "body"}
    assert "createCommitOnBranch" in body["query"]


def test_signed_commit_creates_a_missing_branch(tmp_path):
    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    api = FakeApi(branch_exists=False)
    signed.signed_commit(api, "o/r", "chore/b", BASE, "s", "", ["f.txt"], tmp_path)
    assert api.calls[1] == ("POST", "/repos/o/r/git/refs", {"ref": "refs/heads/chore/b", "sha": BASE})


def test_signed_commit_checks_paths_before_touching_the_branch(tmp_path):
    api = FakeApi()
    with pytest.raises(ValueError):
        signed.signed_commit(api, "o/r", "chore/b", BASE, "s", "", ["../x"], tmp_path)
    assert api.calls == []


def test_signed_commit_raises_on_graphql_errors(tmp_path):
    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    api = FakeApi(errors=[{"message": "expectedHeadOid mismatch"}])
    with pytest.raises(RuntimeError, match="expectedHeadOid mismatch"):
        signed.signed_commit(api, "o/r", "chore/b", BASE, "s", "", ["f.txt"], tmp_path)


def test_main_needs_a_token(monkeypatch, capsys):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert signed.main(["--repo", "o/r", "--branch", "b", "--base", BASE, "--headline", "s", "f"]) == 1
    assert "GH_TOKEN" in capsys.readouterr().err


def test_bump_workflows_commit_through_the_api():
    """plai-crew's bump commits go through createCommitOnBranch, so GitHub signs them."""
    workflows = Path(__file__).resolve().parent.parent / ".github" / "workflows"
    bumps = {
        "bump-collection-pins.yml": ("chore/bump-collection-git-pins", bump_collection_pins),
        "bump-openshell-pins.yml": ("chore/bump-openshell-pins", bump_openshell_pins),
        "bump-ee-base.yml": ("chore/bump-ee-base", bump_ee_base),
        "bump-provider-sdks.yml": ("chore/bump-provider-sdks", bump_provider_sdks),
    }
    for name, (branch, script) in bumps.items():
        jobs = yaml.safe_load((workflows / name).read_text(encoding="utf-8"))["jobs"]
        refresh, publish = jobs["refresh"], jobs["publish"]
        # The job that resolves, compiles or verifies holds no credentials.
        assert "environment" not in refresh, name
        assert "permissions" not in refresh, name
        assert "secrets." not in yaml.safe_dump(refresh), name
        # The job with the App key runs on a fresh runner after it, and runs no resolver or build.
        assert publish["needs"] == "refresh", name
        assert "needs.refresh.outputs.moved == 'true'" in publish["if"], name
        assert "default_branch" in publish["if"], name
        assert publish["environment"] == "plaibook-crew", name
        dumped = yaml.safe_dump(publish["steps"])
        for runner in ("uv ", "pip ", "pytest", "setup-uv", "cosign", "--write"):
            assert runner not in dumped, (name, runner)
        steps = {step["name"]: step for step in publish["steps"]}
        mint = steps["Mint a plai-crew installation token"]["run"]
        assert "--permission contents=write" in mint, name
        assert "--permission pull_requests=write" in mint, name
        assert "workflows" not in mint, name
        run = steps["Open or update the pull request"]["run"]
        commands = [line.strip() for line in run.splitlines() if not line.strip().startswith("#")]
        assert any(line.startswith("python3 scripts/github_signed_commit.py") for line in commands), name
        assert not any(re.match(r"git (push|commit|checkout)\b", line) for line in commands), name
        assert f"--branch {branch}" in run, name
        assert '--base "$GITHUB_SHA"' in run, name
        assert f"--head {branch}" in run, name
        assert '--root "${out}/files"' in run, name
        # A bump never deletes, so a file missing from the artifact fails the commit.
        assert "--no-delete" in run, name
        # upload-artifact drops dot paths such as .github/ unless told to keep them.
        upload = next(step for step in refresh["steps"] if step["name"] == "Upload the changed files")
        assert upload["with"]["include-hidden-files"] is True, name
        # Only the files the bump script owns can reach the commit.
        assert sorted(re.findall(r"--allow (\S+)", run)) == sorted(script.COMMIT_PATHS), name
        # An open PR gets the new body, not only the new commit.
        assert '-F "body=@${out}/pr.md"' in run, name


def test_collection_bump_keeps_the_dispatch_payload_out_of_the_shell():
    workflow = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "bump-collection-pins.yml"
    steps = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]["refresh"]["steps"]
    source = next(step for step in steps if step["name"] == "Record dispatch source")
    assert "client_payload" not in source["run"]
    assert "client_payload" in yaml.safe_dump(source["env"])
    # Caller text reaches the PR body only when it has the expected shape.
    assert '=~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]' in source["run"]
    assert '=~ ^[0-9a-f]{7,40}$ ]]' in source["run"]
