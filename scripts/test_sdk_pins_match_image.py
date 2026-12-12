# -*- coding: utf-8 -*-
"""Provider SDK pins agree across the image, the hashed files and uv.lock.

``ensure_provider_sdk`` installs the hashed pin whenever the interpreter has
another version. Inside the execution environment that install runs as a
non-root uid against root-owned site-packages, so a drifted pin breaks every
review there. A bump to ``execution-environment-requirements.in`` has to move
the hashed file in the same pull request. Dependabot cannot, so it ignores
these SDKs: bump-provider-sdks.yml and bump-openshell-pins.yml move them.
"""

from __future__ import annotations

import re
from pathlib import Path

import bump_provider_sdks
import yaml
from packaging.markers import Marker

from plaibook.pip_hashed import pinned_versions

ROOT = Path(__file__).resolve().parents[1]
IMAGE = ROOT / "execution-environment-requirements.txt"
LOCK = ROOT / "uv.lock"

# distribution -> (hashed requirements file, the .in file it is compiled from)
SDKS = {
    "openai": ("openai-requirements.txt", "openai.in"),
    "anthropic": ("claude-requirements.txt", "claude.in"),
    "claude-agent-sdk": ("claude-requirements.txt", "claude.in"),
    "google-genai": ("gemini-requirements.txt", "gemini.in"),
    "xai-sdk": ("xai-requirements.txt", "xai.in"),
    "openshell": ("openshell-requirements.txt", "openshell.in"),
}
REGENERATE = "./scripts/compile-hashed-sdks.sh"
# plaibook itself depends on these, so uv.lock has to carry them. The other
# SDKs are collection dependencies, installed only from plaibook/hashed and
# the image; uv.lock is compared for them only if one becomes a dependency.
IN_LOCK = {"openshell"}

_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]+\])?==([^\\\s;]+)\s*(?:;\s*([^\\]*?))?\s*\\?$")
_LOCK_PACKAGE = re.compile(r'^\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"', re.M)


def _image_python() -> dict[str, str]:
    text = IMAGE.read_text(encoding="utf-8")
    match = re.search(r"--python-version (\d+)\.(\d+)", text)
    assert match, f"{IMAGE.name} header does not name --python-version"
    major, minor = match.groups()
    return {"python_version": f"{major}.{minor}", "python_full_version": f"{major}.{minor}.0"}


def _image_pins(env: dict[str, str]) -> dict[str, str]:
    pins: dict[str, str] = {}
    for raw in IMAGE.read_text(encoding="utf-8").splitlines():
        match = _PIN.match(raw.strip())
        if not match:
            continue
        marker = (match.group(3) or "").strip()
        if marker and not Marker(marker).evaluate(env):
            continue
        pins[match.group(1).lower().replace("_", "-")] = match.group(2)
    return pins


def _lock_versions() -> dict[str, set[str]]:
    versions: dict[str, set[str]] = {}
    for name, version in _LOCK_PACKAGE.findall(LOCK.read_text(encoding="utf-8")):
        versions.setdefault(name.lower().replace("_", "-"), set()).add(version)
    return versions


def test_provider_sdk_pins_match_the_image():
    env = _image_python()
    image = _image_pins(env)
    lock = _lock_versions()
    problems = []
    for dist, (hashed_file, in_file) in SDKS.items():
        want = image.get(dist)
        assert want, f"{IMAGE.name} has no pin for {dist}"
        hashed = pinned_versions(hashed_file, env).get(dist)
        locked = lock.get(dist)
        if hashed != want:
            problems.append(
                f"{dist}: the image installs {want} ({IMAGE.name}) but plaibook/hashed/{hashed_file} "
                f"pins {hashed} for Python {env['python_version']}. Set {dist} to {want} in "
                f"plaibook/hashed/{in_file}, then run {REGENERATE}."
            )
        if not locked and dist in IN_LOCK:
            problems.append(f"{dist}: uv.lock has no entry. Add {want} to uv.lock (uv lock), then run {REGENERATE}.")
        elif locked and want not in locked:
            problems.append(
                f"{dist}: the image installs {want} ({IMAGE.name}) but uv.lock has "
                f"{', '.join(sorted(locked))}. Move both to the same version (uv lock), then run {REGENERATE}."
            )
    assert problems == [], "\n".join(problems)


def test_the_image_pins_every_provider_sdk():
    image = _image_pins(_image_python())
    assert set(SDKS) <= set(image)


def test_uv_lock_carries_the_plaibook_sdk_dependencies():
    assert IN_LOCK <= set(_lock_versions())


def _dependabot_uv_ignores() -> set[str]:
    document = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    uv = next(item for item in document["updates"] if item["package-ecosystem"] == "uv")
    return {item["dependency-name"] for item in uv.get("ignore", [])}


def test_dependabot_ignores_every_checked_sdk():
    """A Dependabot bump of one of these fails this file's pin check, so Dependabot must not open one."""
    assert set(SDKS) <= _dependabot_uv_ignores()


def test_a_bump_workflow_owns_every_checked_sdk():
    assert set(bump_provider_sdks.SDKS) | {"openshell"} == set(SDKS)
    for dist, sdk in bump_provider_sdks.SDKS.items():
        assert sdk.hashed_in == SDKS[dist][1]
