#!/usr/bin/env python3
"""Move the provider SDK pins in the image and the hashed files together.

Dependabot ignores these SDKs: it can bump the image requirements but not
plaibook/hashed, and scripts/test_sdk_pins_match_image.py fails when the two
differ. For each SDK this picks the newest stable PyPI release that the
collection's declared range allows (requirements.txt, or pyproject.toml, at
the SHA pinned in collections-requirements.yml) and that supports the oldest
Python its hashed file is compiled for. It rewrites the pins, recompiles the
image lock and the hashed files, and moves the versions quoted in the docs and
the EE image test.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import yaml
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version

ROOT = Path(__file__).resolve().parent.parent
IMAGE_IN = "execution-environment-requirements.in"
COLLECTIONS = "collections-requirements.yml"
QUOTING = ("docs/dependency-map.md", "scripts/test_ee_image.py")
TIMEOUT_SECONDS = 60


@dataclass(frozen=True)
class Sdk:
    hashed_in: str
    collection: str
    # Oldest Python the hashed pin is compiled for (compile-hashed-sdks.sh).
    oldest_python: str
    # Marker on the hashed line that follows the image pin, if the file has more than one.
    marker: str = ""


SDKS = {
    "openai": Sdk("openai.in", "ansible-openai", "3.10"),
    "anthropic": Sdk("claude.in", "ansible-claude", "3.10"),
    "claude-agent-sdk": Sdk("claude.in", "ansible-claude", "3.10"),
    # gemini.in keeps google-genai 2.x for Python 3.10 behind a marker; only the 3.11+ line moves.
    "google-genai": Sdk("gemini.in", "ansible-gemini", "3.11", 'python_version >= "3.11"'),
    "xai-sdk": Sdk("xai.in", "ansible-xai", "3.10"),
}
IMAGE_COMPILE = (
    "uv pip compile --generate-hashes --universal --python-version 3.12 --no-annotate --no-strip-extras"
    f" {IMAGE_IN} -o execution-environment-requirements.txt"
)
HASHED_COMPILE = "./scripts/compile-hashed-sdks.sh"
# Everything a bump may change. The workflow commits only these.
COMMIT_PATHS = (
    IMAGE_IN,
    "execution-environment-requirements.txt",
    *sorted({f"plaibook/hashed/{sdk.hashed_in}" for sdk in SDKS.values()}),
    *sorted({f"plaibook/hashed/{sdk.hashed_in[:-3]}-requirements.txt" for sdk in SDKS.values()}),
    "uv.lock",
    *QUOTING,
)
_LOCK_NAME = re.compile(r'^name = "([^"]+)"$', re.M)

Fetch = Callable[[str], bytes]


def _fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
        return response.read()


def _pin_line(dist: str, marker: str = "") -> re.Pattern[str]:
    tail = rf";\s*{re.escape(marker)}" if marker else ""
    return re.compile(rf"(?m)^({re.escape(dist)}(?:\[[^\]]+\])?==)([^\s;]+)(\s*{tail})\s*$")


def image_pins(text: str) -> dict[str, str]:
    pins = {}
    for dist in SDKS:
        match = _pin_line(dist).search(text)
        if not match:
            raise ValueError(f"no {dist} pin in {IMAGE_IN}")
        pins[dist] = match.group(2)
    return pins


def set_pin(text: str, dist: str, version: str, marker: str = "") -> str:
    pattern = _pin_line(dist, marker)
    if len(pattern.findall(text)) != 1:
        raise ValueError(f"expected one {dist} pin{' for ' + marker if marker else ''}")
    return pattern.sub(lambda match: f"{match.group(1)}{version}{match.group(3)}", text)


def collection_shas(root: Path) -> dict[str, str]:
    document = yaml.safe_load((root / COLLECTIONS).read_text(encoding="utf-8"))
    shas = {}
    for item in document["collections"]:
        name = str(item["name"]).rstrip("/").removesuffix(".git").rsplit("/", 1)[-1]
        shas[name] = str(item["version"]).split()[0]
    return shas


def _requirements_from_pyproject(text: str) -> list[str]:
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        import tomli as tomllib  # type: ignore[no-redef]
    return list(tomllib.loads(text).get("project", {}).get("dependencies", []))


def collection_range(dist: str, collection: str, sha: str, fetch: Fetch = _fetch) -> SpecifierSet:
    """The collection's declared range for dist at sha."""
    base = f"https://raw.githubusercontent.com/aknochow/{collection}/{sha}"
    lines: list[str] = []
    try:
        lines = fetch(f"{base}/requirements.txt").decode("utf-8").splitlines()
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        lines = _requirements_from_pyproject(fetch(f"{base}/pyproject.toml").decode("utf-8"))
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            requirement = Requirement(line)
        except InvalidRequirement:
            continue
        if requirement.name.lower() == dist:
            return requirement.specifier
    raise ValueError(f"{collection}@{sha[:7]} declares no {dist} range")


def newest_allowed(releases: dict[str, list[dict]], allowed: SpecifierSet, oldest_python: str) -> str:
    """Newest stable, unyanked release inside allowed that supports oldest_python."""
    python = Version(f"{oldest_python}.0")
    best: Version | None = None
    for raw, files in releases.items():
        try:
            version = Version(raw)
        except InvalidVersion:
            continue
        if version.is_prerelease or version.is_devrelease or version not in allowed:
            continue
        live = [item for item in files if not item.get("yanked")]
        if not live:
            continue
        requires = {item.get("requires_python") or "" for item in live}
        if not any(not spec or python in SpecifierSet(spec) for spec in requires):
            continue
        if best is None or version > best:
            best = version
    if best is None:
        raise ValueError(f"no release inside {allowed} supports Python {oldest_python}")
    return str(best)


def pypi_releases(dist: str, fetch: Fetch = _fetch) -> dict[str, list[dict]]:
    return json.loads(fetch(f"https://pypi.org/pypi/{dist}/json"))["releases"]


def choose_versions(root: Path, fetch: Fetch = _fetch) -> dict[str, str]:
    shas = collection_shas(root)
    chosen = {}
    for dist, sdk in SDKS.items():
        allowed = collection_range(dist, sdk.collection, shas[sdk.collection], fetch)
        chosen[dist] = newest_allowed(pypi_releases(dist, fetch), allowed, sdk.oldest_python)
    return chosen


def move_quotes(text: str, moves: dict[str, tuple[str, str]]) -> str:
    """Replace dist==old, with or without extras, in a doc or test."""
    for dist, (old, new) in moves.items():
        pattern = re.compile(rf"(?<![\w.-])({re.escape(dist)}(?:\[[^\]]+\])?==){re.escape(old)}(?![\w.])")
        text = pattern.sub(lambda match, new=new: f"{match.group(1)}{new}", text)
    return text


def write_moves(root: Path, moves: dict[str, tuple[str, str]], run=subprocess.run) -> None:
    image = root / IMAGE_IN
    text = image.read_text(encoding="utf-8")
    for dist, (_, new) in moves.items():
        text = set_pin(text, dist, new)
    image.write_text(text, encoding="utf-8")
    for dist, (_, new) in moves.items():
        sdk = SDKS[dist]
        hashed = root / "plaibook" / "hashed" / sdk.hashed_in
        hashed.write_text(set_pin(hashed.read_text(encoding="utf-8"), dist, new, sdk.marker), encoding="utf-8")
    upgrades = [part for dist in moves for part in ("--upgrade-package", dist)]
    run([*IMAGE_COMPILE.split(), *upgrades], check=True, cwd=root, timeout=600)  # noqa: S603
    run([HASHED_COMPILE], check=True, cwd=root, timeout=1200)  # noqa: S603
    locked = set(_LOCK_NAME.findall((root / "uv.lock").read_text(encoding="utf-8")))
    in_lock = [part for dist in moves if dist in locked for part in ("--upgrade-package", dist)]
    if in_lock:
        run(["uv", "lock", *in_lock], check=True, cwd=root, timeout=600)  # noqa: S603
    for name in QUOTING:
        path = root / name
        path.write_text(move_quotes(path.read_text(encoding="utf-8"), moves), encoding="utf-8")


def changed_paths(root: Path, run=subprocess.run) -> list[str]:
    """Paths the bump changed. Refuses any change outside COMMIT_PATHS."""
    result = run(  # noqa: S603
        ["git", "diff", "--name-only"], check=True, cwd=root, timeout=60, capture_output=True, text=True
    )
    changed = [line for line in result.stdout.splitlines() if line]
    unexpected = sorted(set(changed) - set(COMMIT_PATHS))
    if unexpected:
        raise ValueError(f"the bump changed files it does not own: {', '.join(unexpected)}")
    return changed


def pr_body(moves: dict[str, tuple[str, str]], held: dict[str, str]) -> str:
    rows = "\n".join(f"| {dist} | `{old}` | `{new}` |" for dist, (old, new) in moves.items())
    body = (
        "Moves the provider SDK pins in the image and in `plaibook/hashed` together.\n\n"
        "| Package | From | To |\n|---|---|---|\n"
        f"{rows}\n\n"
        "Each version is the newest stable release inside the collection's declared range "
        "at the SHA in `collections-requirements.yml` that supports the oldest Python its hashed "
        "file is compiled for. The image lock was recompiled with `--upgrade-package`, the hashed "
        f"files with `{HASHED_COMPILE}`, and `docs/dependency-map.md` and `scripts/test_ee_image.py` "
        "quote the new versions. The workflow ran `scripts/test_sdk_pins_match_image.py` before "
        "opening this pull request.\n"
    )
    if held:
        notes = "\n".join(f"- {dist}: {reason}" for dist, reason in held.items())
        body += f"\nHeld back:\n\n{notes}\n"
    return body


def main(argv: list[str] | None = None, root: Path = ROOT, fetch: Fetch = _fetch, run=subprocess.run) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="rewrite the pins and recompile")
    parser.add_argument("--pr-body", metavar="PATH", help="write a markdown pull request body to PATH")
    parser.add_argument("--paths-file", metavar="PATH", help="with --write, list the changed paths in PATH")
    args = parser.parse_args(argv)
    try:
        current = image_pins((root / IMAGE_IN).read_text(encoding="utf-8"))
        chosen = choose_versions(root, fetch)
    except (OSError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    moves, held = {}, {}
    for dist, new in chosen.items():
        old = current[dist]
        if Version(new) > Version(old):
            moves[dist] = (old, new)
        elif Version(new) < Version(old):
            held[dist] = f"pinned {old} is newer than the newest allowed release, {new}; left as is"
    for dist, reason in held.items():
        print(f"{dist}: {reason}")
    if not moves:
        print("No SDK pin moved.")
        return 0
    for dist, (old, new) in moves.items():
        print(f"{dist} {old} -> {new}")
    if args.write:
        try:
            write_moves(root, moves, run)
            changed = changed_paths(root, run)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if args.paths_file:
            Path(args.paths_file).write_text("".join(f"{name}\n" for name in changed), encoding="utf-8")
    if args.pr_body:
        Path(args.pr_body).write_text(pr_body(moves, held), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
