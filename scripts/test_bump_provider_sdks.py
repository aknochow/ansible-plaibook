# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import re
import subprocess
import urllib.error
from pathlib import Path

import bump_provider_sdks as bump
import pytest
import yaml
from packaging.specifiers import SpecifierSet

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "bump-provider-sdks.yml"

IMAGE_IN = (
    "# image pins\n"
    "anthropic[vertex]==2.18.0\n"
    "claude-agent-sdk==0.2.190\n"
    "google-genai==3.8.0\n"
    "openai==3.66.0\n"
    "openshell==0.1.12\n"
    "xai-sdk==1.21.0\n"
)
HASHED = {
    "openai.in": "# c\nopenai==3.66.0\n",
    "claude.in": "anthropic[vertex]==2.18.0\nclaude-agent-sdk==0.2.190\n",
    "gemini.in": 'google-genai==3.8.0; python_version >= "3.11"\ngoogle-genai==2.27.0; python_version < "3.11"\n',
    "xai.in": "xai-sdk==1.21.0\n",
}
DOC = (
    "| anthropic | `anthropic[vertex]==2.18.0` | `anthropic==2.18.0` |\n"
    "| google-genai | `google-genai==3.8.0` | `google-genai==3.8.0` (2.27.0 on Python 3.10) |\n"
    "| openai | `openai==3.66.0` | also `aknochow.openai==3.66.0` stays |\n"
)
COLLECTIONS = {
    "collections": [
        {"name": f"https://github.com/aknochow/{name}.git", "type": "git", "version": f"{name[-3:]}sha"}
        for name in ("ansible-openai", "ansible-claude", "ansible-gemini", "ansible-xai")
    ]
}


def _release(requires: str | None = None, yanked: bool = False) -> list[dict]:
    return [{"requires_python": requires, "yanked": yanked}]


def _tree(tmp_path: Path) -> Path:
    (tmp_path / "plaibook" / "hashed").mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / bump.IMAGE_IN).write_text(IMAGE_IN, encoding="utf-8")
    for name, text in HASHED.items():
        (tmp_path / "plaibook" / "hashed" / name).write_text(text, encoding="utf-8")
    (tmp_path / "docs" / "dependency-map.md").write_text(DOC, encoding="utf-8")
    (tmp_path / "scripts" / "test_ee_image.py").write_text('PINS = ["openai==3.66.0"]\n', encoding="utf-8")
    (tmp_path / "uv.lock").write_text('[[package]]\nname = "openshell"\nversion = "0.1.12"\n', encoding="utf-8")
    (tmp_path / bump.COLLECTIONS).write_text(yaml.safe_dump(COLLECTIONS), encoding="utf-8")
    return tmp_path


def _fetcher(releases: dict[str, dict[str, list[dict]]]):
    ranges = {
        "ansible-openai": b"openai>=1.58.0\n",
        "ansible-claude": b"anthropic[vertex]>=0.84.0\nclaude-agent-sdk>=0.2.144\n",
        "ansible-gemini": b"google-genai>=1.0.0\n",
    }

    def fetch(url: str) -> bytes:
        if url.startswith("https://pypi.org/pypi/"):
            dist = url.split("/")[4]
            return json.dumps({"releases": releases.get(dist, {})}).encode()
        collection = url.split("/")[4]
        if url.endswith("/requirements.txt"):
            if collection in ranges:
                return ranges[collection]
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        if url.endswith("/pyproject.toml") and collection == "ansible-xai":
            return b'[project]\ndependencies = ["xai-sdk>=1.21.0"]\n'
        raise AssertionError(url)

    return fetch


CURRENT = {
    "openai": {"3.66.0": _release(">=3.9")},
    "anthropic": {"2.18.0": _release(">=3.9")},
    "claude-agent-sdk": {"0.2.190": _release(">=3.10")},
    "google-genai": {"3.8.0": _release(">=3.11")},
    "xai-sdk": {"1.21.0": _release(">=3.10")},
}


def test_newest_allowed_skips_prereleases_yanked_and_unsupported_python():
    releases = {
        "3.70.0rc1": _release(),
        "3.69.0": _release(yanked=True),
        "3.68.0": _release(">=3.11"),
        "3.67.0": _release(">=3.9"),
        "3.66.0": _release(">=3.9"),
        "not-a-version": _release(),
    }
    assert bump.newest_allowed(releases, SpecifierSet(">=1.58.0"), "3.10") == "3.67.0"
    assert bump.newest_allowed(releases, SpecifierSet(">=1.58.0"), "3.11") == "3.68.0"


def test_newest_allowed_stays_inside_the_collection_range():
    releases = {"4.0.0": _release(), "3.67.0": _release()}
    assert bump.newest_allowed(releases, SpecifierSet(">=1.58.0,<4"), "3.10") == "3.67.0"
    with pytest.raises(ValueError, match="no release"):
        bump.newest_allowed(releases, SpecifierSet("<1"), "3.10")


def test_collection_range_reads_requirements_then_pyproject():
    fetch = _fetcher({})
    assert bump.collection_range("openai", "ansible-openai", "sha", fetch) == SpecifierSet(">=1.58.0")
    assert bump.collection_range("anthropic", "ansible-claude", "sha", fetch) == SpecifierSet(">=0.84.0")
    assert bump.collection_range("xai-sdk", "ansible-xai", "sha", fetch) == SpecifierSet(">=1.21.0")
    with pytest.raises(ValueError, match="declares no"):
        bump.collection_range("google-genai", "ansible-openai", "sha", fetch)


def test_collection_shas_come_from_collections_requirements(tmp_path):
    shas = bump.collection_shas(_tree(tmp_path))
    assert shas["ansible-openai"] == "naisha"
    assert shas["ansible-xai"] == "xaisha"


def test_set_pin_moves_only_the_marked_gemini_line():
    text = bump.set_pin(HASHED["gemini.in"], "google-genai", "3.9.0", bump.SDKS["google-genai"].marker)
    assert 'google-genai==3.9.0; python_version >= "3.11"' in text
    assert 'google-genai==2.27.0; python_version < "3.11"' in text


def test_set_pin_keeps_extras():
    assert bump.set_pin(HASHED["claude.in"], "anthropic", "2.20.0").startswith("anthropic[vertex]==2.20.0\n")


def test_move_quotes_keeps_extras_and_other_names():
    out = bump.move_quotes(DOC, {"anthropic": ("2.18.0", "2.20.0"), "openai": ("3.66.0", "3.67.0")})
    assert "`anthropic[vertex]==2.20.0`" in out
    assert "`anthropic==2.20.0`" in out
    assert "`openai==3.67.0`" in out
    assert "aknochow.openai==3.66.0" in out
    assert "2.27.0 on Python 3.10" in out


def test_main_writes_nothing_when_current(tmp_path, capsys):
    root = _tree(tmp_path)
    calls = []
    paths = tmp_path / "paths"
    rc = bump.main(["--write", "--paths-file", str(paths)], root, _fetcher(CURRENT), lambda *a, **k: calls.append(a))
    assert rc == 0
    assert calls == []
    assert not paths.exists()
    assert "No SDK pin moved." in capsys.readouterr().out
    assert (root / bump.IMAGE_IN).read_text(encoding="utf-8") == IMAGE_IN


def test_main_moves_the_image_hashed_docs_and_test_together(tmp_path):
    root = _tree(tmp_path)
    releases = {**CURRENT, "openai": {**CURRENT["openai"], "3.67.0": _release(">=3.9")}}
    calls = []

    def run(args, **kwargs):
        calls.append(list(args))
        if args[:2] == ["git", "diff"]:
            changed = "\n".join(
                [bump.IMAGE_IN, "plaibook/hashed/openai.in", "docs/dependency-map.md", "scripts/test_ee_image.py"]
            )
            return subprocess.CompletedProcess(args, 0, stdout=changed + "\n", stderr="")
        return subprocess.CompletedProcess(args, 0)

    body, paths = tmp_path / "body.md", tmp_path / "paths"
    rc = bump.main(["--write", "--pr-body", str(body), "--paths-file", str(paths)], root, _fetcher(releases), run)
    assert rc == 0
    assert "openai==3.67.0" in (root / bump.IMAGE_IN).read_text(encoding="utf-8")
    assert (root / "plaibook" / "hashed" / "openai.in").read_text(encoding="utf-8") == "# c\nopenai==3.67.0\n"
    assert "`openai==3.67.0`" in (root / "docs" / "dependency-map.md").read_text(encoding="utf-8")
    assert "openai==3.67.0" in (root / "scripts" / "test_ee_image.py").read_text(encoding="utf-8")
    assert calls[0][:3] == ["uv", "pip", "compile"]
    assert calls[0][-2:] == ["--upgrade-package", "openai"]
    assert calls[1] == [bump.HASHED_COMPILE]
    # openai is not in uv.lock, so no uv lock run.
    assert not any(call[:2] == ["uv", "lock"] for call in calls)
    assert "| openai | `3.66.0` | `3.67.0` |" in body.read_text(encoding="utf-8")
    assert paths.read_text(encoding="utf-8").splitlines()[0] == bump.IMAGE_IN


def test_main_refuses_a_change_outside_the_owned_files(tmp_path, capsys):
    root = _tree(tmp_path)
    releases = {**CURRENT, "openai": {**CURRENT["openai"], "3.67.0": _release()}}

    def run(args, **kwargs):
        if args[:2] == ["git", "diff"]:
            return subprocess.CompletedProcess(args, 0, stdout="pyproject.toml\n", stderr="")
        return subprocess.CompletedProcess(args, 0)

    paths = tmp_path / "paths"
    assert bump.main(["--write", "--paths-file", str(paths)], root, _fetcher(releases), run) == 1
    assert "pyproject.toml" in capsys.readouterr().err
    assert not paths.exists()


def test_main_reports_a_pin_newer_than_allowed_without_moving_it(tmp_path, capsys):
    root = _tree(tmp_path)
    releases = {**CURRENT, "openai": {"3.60.0": _release()}}
    assert bump.main([], root, _fetcher(releases), lambda *a, **k: None) == 0
    out = capsys.readouterr().out
    assert "openai: pinned 3.66.0 is newer" in out
    assert "No SDK pin moved." in out


def test_commit_paths_cover_every_hashed_file():
    for sdk in bump.SDKS.values():
        assert f"plaibook/hashed/{sdk.hashed_in}" in bump.COMMIT_PATHS
        assert f"plaibook/hashed/{sdk.hashed_in[:-3]}-requirements.txt" in bump.COMMIT_PATHS
        assert (ROOT / "plaibook" / "hashed" / sdk.hashed_in).is_file()
    for name in bump.COMMIT_PATHS:
        assert (ROOT / name).is_file(), name


def test_real_files_parse():
    pins = bump.image_pins((ROOT / bump.IMAGE_IN).read_text(encoding="utf-8"))
    assert set(pins) == set(bump.SDKS)
    shas = bump.collection_shas(ROOT)
    for sdk in bump.SDKS.values():
        assert len(shas[sdk.collection]) == 40


def _load(path: Path) -> dict:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if True in document and "on" not in document:
        document["on"] = document.pop(True)
    return document


def test_workflow_refreshes_without_credentials_and_publishes_from_a_fresh_job():
    document = _load(WORKFLOW)
    assert document["permissions"] == {"contents": "read"}
    assert document["on"]["schedule"] == [{"cron": "17 7 * * 1"}]
    assert "workflow_dispatch" in document["on"]
    refresh, publish = document["jobs"]["refresh"], document["jobs"]["publish"]
    # The job that runs code from new PyPI releases holds no secret and no environment.
    assert "environment" not in refresh
    assert "secrets." not in yaml.safe_dump(refresh)
    assert "permissions" not in refresh
    names = [step["name"] for step in refresh["steps"]]
    order = ["Refresh the pins", "Check the pins agree", "Collect the changed files", "Upload the changed files"]
    assert [names.index(name) for name in order] == sorted(names.index(name) for name in order)
    assert "scripts/test_sdk_pins_match_image.py" in refresh["steps"][names.index("Check the pins agree")]["run"]
    # The publishing job gets the key, on a fresh runner, and runs no resolver or build.
    assert publish["needs"] == "refresh"
    assert "needs.refresh.outputs.moved == 'true'" in publish["if"]
    assert "default_branch" in publish["if"]
    assert publish["environment"] == "plaibook-crew"
    dumped = yaml.safe_dump(publish["steps"])
    for runner in ("uv ", "uv\n", "pip ", "pytest", "setup-uv", "--write"):
        assert runner not in dumped
    steps = {step["name"]: step for step in publish["steps"]}
    mint = steps["Mint a plai-crew installation token"]["run"]
    assert "--permission contents=write" in mint
    assert "--permission pull_requests=write" in mint
    assert "workflows" not in mint
    run = steps["Open or update the pull request"]["run"]
    assert "scripts/github_signed_commit.py" in run
    assert '--root "${out}/files"' in run
    assert "git push" not in run
    assert "git commit" not in run
    assert "chore/bump-provider-sdks" in run
    # Only the files the bump script owns can reach the commit.
    allowed = re.findall(r"--allow (\S+)", run)
    assert sorted(allowed) == sorted(bump.COMMIT_PATHS)
    # An open PR gets the new body, not only the new commit.
    assert '-F "body=@${out}/pr.md"' in run
