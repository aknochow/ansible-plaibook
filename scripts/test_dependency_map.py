# -*- coding: utf-8 -*-
"""The dependency map names the pins the repositories actually record."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MAP = ROOT / "docs" / "dependency-map.md"
REQUIREMENTS = ROOT / "collections-requirements.yml"
HASHED = ROOT / "plaibook" / "hashed"
RUN = ROOT / ".github" / "workflows" / "plai-review-run.yml"
CALLER = ROOT / ".github" / "workflows" / "plai-review.yml"
_SHA = re.compile(r"\b[0-9a-f]{40}\b")
_DIRECT = (
    "anthropic",
    "claude-agent-sdk",
    "google-genai",
    "openai",
    "openshell",
)


def _hashed_pins(name: str) -> set[str]:
    """Every ``name==version`` in the hashed files, markers dropped.

    gemini pins google-genai once per Python range, so one name can
    have two versions.
    """
    prefix = f"{name}=="
    found = set()
    for path in sorted(HASHED.glob("*-requirements.txt")):
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip().rstrip("\\").strip()
            if stripped.startswith(prefix):
                found.add(stripped.split(";", 1)[0].strip())
    assert found, name
    return found


def test_dependency_map_names_every_collection_sha():
    text = MAP.read_text(encoding="utf-8")
    document = yaml.safe_load(REQUIREMENTS.read_text(encoding="utf-8"))
    shas = [item["version"].split()[0] for item in document["collections"]]
    assert shas
    assert all(_SHA.fullmatch(sha) for sha in shas)
    missing = [sha for sha in shas if sha not in text]
    assert missing == []


def test_dependency_map_names_image_pins():
    text = MAP.read_text(encoding="utf-8")
    pins = {}
    for line in (ROOT / "execution-environment-requirements.in").read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or "==" not in stripped:
            continue
        name = stripped.split("==", 1)[0].split("[", 1)[0]
        pins[name] = stripped
    missing = [pins[name] for name in _DIRECT if name in pins and pins[name] not in text]
    assert missing == []
    assert set(_DIRECT) <= set(pins)
    assert "cursor-sdk" not in text


def test_dependency_map_names_hashed_sdk_pins():
    text = MAP.read_text(encoding="utf-8")
    missing = [pin for name in _DIRECT for pin in sorted(_hashed_pins(name)) if f"`{pin}`" not in text]
    assert missing == []


def test_dependency_map_names_review_workflow_pins():
    text = MAP.read_text(encoding="utf-8")
    run = RUN.read_text(encoding="utf-8")
    caller = CALLER.read_text(encoding="utf-8")
    checkout_refs = set(re.findall(r'ref:\s*"([0-9a-f]{40})"', run))
    assert len(checkout_refs) == 1
    caller_refs = set(re.findall(r"plai-review-run\.yml@([0-9a-f]{40})", caller))
    assert len(caller_refs) == 1
    pins = (ROOT / ".github" / "openshell-pins.env").read_text(encoding="utf-8")
    gateway = re.search(r"^OPENSHELL_VERSION=(\S+)", pins, re.M)
    installer = re.search(r"^OPENSHELL_INSTALLER_COMMIT=(\S+)", pins, re.M)
    image = re.search(r"^SANDBOX_IMAGE=(\S+)", pins, re.M)
    assert gateway and installer and image
    required = [
        checkout_refs.pop(),
        caller_refs.pop(),
        gateway.group(1),
        installer.group(1),
        image.group(1),
    ]
    missing = [pin for pin in required if pin not in text]
    assert missing == []


def test_entry_points_link_the_dependency_map():
    expected = {
        "README.md": "docs/dependency-map.md",
        "AGENTS.md": "docs/dependency-map.md",
        "CONTRIBUTING.md": "docs/dependency-map.md",
        "docs/index.md": "dependency-map.md",
    }
    for relative, needle in expected.items():
        assert needle in (ROOT / relative).read_text(encoding="utf-8"), relative
