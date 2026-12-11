# -*- coding: utf-8 -*-
from __future__ import annotations

from pathlib import Path

import bump_ee_base as bump
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
EE_TEXT = (
    "images:\n"
    "  base_image:\n"
    f"    name: registry.access.redhat.com/hi/python:3.12-builder@{OLD}\n"
)


def _tree(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    (tmp_path / bump.EE).write_text(EE_TEXT, encoding="utf-8")
    (tmp_path / "scripts" / "test_ee_image.py").write_text(f'BASE = "x@{OLD}"\n', encoding="utf-8")
    return tmp_path


def _load(path: Path) -> dict:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if True in document and "on" not in document:
        document["on"] = document.pop(True)
    return document


def test_read_base_finds_the_repository_tag_and_digest(tmp_path):
    root = _tree(tmp_path)
    assert bump.read_base(root) == (
        "registry.access.redhat.com/hi/python:3.12-builder",
        "hi/python",
        "3.12-builder",
        OLD,
    )


def test_read_base_matches_the_real_pin():
    image, repository, tag, digest = bump.read_base()
    assert image == "registry.access.redhat.com/hi/python:3.12-builder"
    assert digest in (ROOT / "scripts" / "test_ee_image.py").read_text(encoding="utf-8")


def test_read_base_refuses_an_unpinned_base(tmp_path):
    root = _tree(tmp_path)
    (root / bump.EE).write_text(EE_TEXT.replace(f"@{OLD}", ""), encoding="utf-8")
    with pytest.raises(ValueError, match="found 0"):
        bump.read_base(root)


def test_main_writes_nothing_when_current(monkeypatch, tmp_path):
    root = _tree(tmp_path)
    monkeypatch.setattr(bump, "registry_digest", lambda repository, tag: OLD)
    body = tmp_path / "body.md"
    assert bump.main(["--write", "--pr-body", str(body)], root) == 0
    assert (root / bump.EE).read_text(encoding="utf-8") == EE_TEXT
    assert not body.exists()


def test_main_moves_every_quote_of_the_digest(monkeypatch, tmp_path):
    root = _tree(tmp_path)
    seen = []
    monkeypatch.setattr(bump, "registry_digest", lambda repository, tag: seen.append((repository, tag)) or NEW)
    body = tmp_path / "body.md"
    assert bump.main(["--write", "--pr-body", str(body)], root) == 0
    assert seen == [("hi/python", "3.12-builder")]
    assert NEW in (root / bump.EE).read_text(encoding="utf-8")
    assert OLD not in (root / "scripts" / "test_ee_image.py").read_text(encoding="utf-8")
    text = body.read_text(encoding="utf-8")
    assert OLD in text and NEW in text
    assert "ee_verify_base.sh" in text


def test_main_without_write_changes_nothing(monkeypatch, tmp_path):
    root = _tree(tmp_path)
    monkeypatch.setattr(bump, "registry_digest", lambda repository, tag: NEW)
    assert bump.main([], root) == 0
    assert (root / bump.EE).read_text(encoding="utf-8") == EE_TEXT


def test_main_fails_when_the_registry_gives_no_digest(monkeypatch, tmp_path, capsys):
    root = _tree(tmp_path)

    def no_digest(repository, tag):
        raise ValueError("no index digest")

    monkeypatch.setattr(bump, "registry_digest", no_digest)
    assert bump.main(["--write"], root) == 1
    assert "no index digest" in capsys.readouterr().err
    assert (root / bump.EE).read_text(encoding="utf-8") == EE_TEXT


def test_bump_workflow_verifies_the_signature_before_minting_a_token():
    document = _load(ROOT / ".github" / "workflows" / "bump-ee-base.yml")
    assert document["permissions"] == {"contents": "read"}
    job = document["jobs"]["bump"]
    assert "default_branch" in job["if"]
    assert job["environment"] == "plaibook-crew"
    steps = job["steps"]
    names = [step["name"] for step in steps]
    assert names.index("Install cosign") < names.index("Verify the base image signature")
    assert names.index("Refresh the pin") < names.index("Verify the base image signature")
    assert names.index("Verify the base image signature") < names.index("Mint a plai-crew installation token")
    verify = steps[names.index("Verify the base image signature")]
    assert verify["run"] == "scripts/ee_verify_base.sh"
    mint = steps[names.index("Mint a plai-crew installation token")]
    assert "PLAI_CREW_PRIVATE_KEY" in mint["env"]
    for step in steps[: names.index("Mint a plai-crew installation token")]:
        assert "secrets." not in yaml.safe_dump(step)
    run = steps[names.index("Open or update the pull request")]["run"]
    assert "git add -u" not in run
    for name in (bump.EE, *bump.QUOTING):
        assert name in run
    assert "chore/bump-ee-base" in run


def test_rescan_only_warns_on_a_newer_base_digest():
    document = _load(ROOT / ".github" / "workflows" / "ee-rescan.yml")
    steps = document["jobs"]["base"]["steps"]
    compare = next(step["run"] for step in steps if step["name"] == "Compare the pin with the registry")
    assert "::error::" not in compare
    assert "exit 1" not in compare
    assert "::warning::" in compare
    assert "bump-ee-base.yml" in compare
    verify = next(step for step in steps if step["name"] == "Verify the base image signature")
    assert verify["run"] == "scripts/ee_verify_base.sh"
    assert "continue-on-error" not in verify
