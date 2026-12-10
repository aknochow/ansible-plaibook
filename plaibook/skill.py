# -*- coding: utf-8 -*-
"""The plai skill: print it, and install it for the agent CLIs on this machine.

The skill is a directory: ``SKILL.md`` plus ``references/*.md``. ``plai
skill`` prints those files from this install, so an agent with a shell can
read them with nothing installed.

Installing is opt-in. ``plai_skill`` in the operator vars.yml is
``enabled`` or ``disabled``. The first interactive plai run with no value
asks once and saves the answer. Nothing is written while it is unset or
disabled.

Locations, and the CLIs that read them:

- ``~/.agents/skills``: Codex, Cursor, OpenCode, pi
- ``~/.claude/skills``: Claude Code (also read by Cursor and OpenCode)
- ``~/.gemini/config/skills``: Antigravity (``agy``)

A location is used only when one of its CLIs is installed. Each copy has a
manifest with the hash of every file plai wrote. plai replaces only a copy
whose files still match it. A hand-edited copy, a copy with no manifest,
and a symlink are reported and left alone.

The skill used to be named ``ansible-plaibook-review``. A copy under that
name that plai wrote and nobody edited is removed once the ``plai`` copy
next to it is in place. Any other copy under the old name is reported, since
agents would load it as a second skill.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, TextIO

SKILL_NAME = "plai"
OLD_SKILL_NAMES = ("ansible-plaibook-review",)
MANIFEST_NAME = ".plaibook-managed.json"
REFERENCES_DIR = "references"
SETTING = "plai_skill"
ENABLED = "enabled"
DISABLED = "disabled"
_VERSION = re.compile(r'(?m)^version:\s*"([^"]+)"')
_PARTS = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_TOPIC = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_STAGING = ".staging-"
_RETIRED = ".retired-"
# A leftover younger than this may belong to a sync that is still running.
_LEFTOVER_AGE_SECONDS = 300

CURRENT = "current"  # matches this install
INSTALLED = "installed"  # written by this sync
UPDATED = "updated"  # replaced by this sync
STALE = "stale"  # plai's copy, different from this install
ADOPT = "adopt"  # same content as this install, no manifest yet
MISSING = "missing"
USER_OWNED = "user-owned"  # not plai's; never replaced
SHARED = "shared"  # this location's folder is another location's folder
OLD_COPY = "old-name"  # plai's copy under the old skill name; removed on sync
MIGRATED = "migrated"  # old-name copy removed by this sync
LEFTOVER = "leftover"  # old-name copy plai did not write, or edited; never removed
ERROR = "error"
_OK = frozenset({CURRENT, INSTALLED, UPDATED, SHARED, MIGRATED})


class SkillError(Exception):
    """The bundled skill, or a topic in it, is missing or malformed."""


@dataclass(frozen=True)
class Location:
    """A user skills directory and the CLIs that read it."""

    key: str
    label: str
    skills_dir: tuple[str, ...]
    commands: tuple[str, ...]
    config_dirs: tuple[tuple[str, ...], ...]


LOCATIONS = (
    Location(
        "claude-code",
        "Claude Code",
        (".claude", "skills"),
        ("claude",),
        ((".claude",),),
    ),
    Location(
        "antigravity",
        "Antigravity (agy)",
        (".gemini", "config", "skills"),
        ("agy",),
        ((".gemini", "config"),),
    ),
    Location(
        "agents",
        "Codex, Cursor, OpenCode, pi",
        (".agents", "skills"),
        ("codex", "cursor-agent", "opencode", "pi"),
        ((".codex",), (".cursor",), (".config", "opencode"), (".pi",)),
    ),
)


@dataclass(frozen=True)
class TargetStatus:
    """What a sync found, or did, at one location."""

    key: str
    label: str
    path: Path
    state: str
    detail: str = ""


# The bundled skill


def bundled_skill_dir() -> Path | None:
    """Skill directory shipped in this install's package data.

    A checkout's ``.agents/skills`` copy is never a source. Copying it would
    carry an unreviewed checkout's agent instructions into the user-wide
    skills directory, where every project's agent sessions load them.
    """
    packaged = Path(__file__).resolve().parent / "share" / "skills" / SKILL_NAME
    return packaged if (packaged / "SKILL.md").is_file() else None


def _skill_files(directory: Path, *, source: bool = False) -> dict[str, bytes]:
    """Every regular file under ``directory``, keyed by POSIX relative path.

    In an installed copy only plai's manifest is skipped, so a hidden file
    the user added makes the copy theirs and is never deleted. In the
    bundled source, dotfiles are skipped. Raises ``SkillError`` on any
    symlink, the manifest included, so a link inside a copy is never
    followed or hashed.
    """
    files: dict[str, bytes] = {}
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if path.is_symlink():
            raise SkillError(f"{relative.as_posix()} is a symlink")
        if relative.as_posix() == MANIFEST_NAME:
            continue
        if source and any(part.startswith(".") for part in relative.parts):
            continue
        if path.is_file():
            files[relative.as_posix()] = path.read_bytes()
    return files


def _bundled() -> tuple[dict[str, bytes], str]:
    directory = bundled_skill_dir()
    if directory is None:
        raise SkillError(f"this install has no bundled skill (share/skills/{SKILL_NAME}/SKILL.md)")
    files = _skill_files(directory, source=True)
    match = _VERSION.search(files["SKILL.md"].decode("utf-8", errors="replace"))
    if not match or _PARTS.fullmatch(match.group(1)) is None:
        raise SkillError(f"{directory / 'SKILL.md'} has no valid version")
    return files, match.group(1)


def topics() -> list[tuple[str, str]]:
    """``(topic, title)`` for each reference file, sorted by topic."""
    directory = bundled_skill_dir()
    if directory is None:
        raise SkillError(f"this install has no bundled skill (share/skills/{SKILL_NAME}/SKILL.md)")
    found = []
    for path in sorted((directory / REFERENCES_DIR).glob("*.md")):
        title = ""
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
        found.append((path.stem, title))
    return found


def read_topic(topic: str | None = None) -> str:
    """SKILL.md, or one reference file, exactly as this install ships it.

    ``topic`` may be given as ``output``, ``output.md`` or
    ``references/output.md``.
    """
    directory = bundled_skill_dir()
    if directory is None:
        raise SkillError(f"this install has no bundled skill (share/skills/{SKILL_NAME}/SKILL.md)")
    if topic is None:
        return (directory / "SKILL.md").read_text(encoding="utf-8")
    name = topic.strip()
    name = name.removeprefix(f"{REFERENCES_DIR}/").removesuffix(".md")
    known = [item for item, _ in topics()]
    if not _TOPIC.fullmatch(name) or name not in known:
        raise SkillError(f"unknown topic {topic!r}; choose one of: {', '.join(known)}")
    return (directory / REFERENCES_DIR / f"{name}.md").read_text(encoding="utf-8")


# Installed copies


def _home(home: Path | None) -> Path:
    return Path.home() if home is None else home


def skill_dir(location: Location, home: Path | None = None, name: str = SKILL_NAME) -> Path:
    return _home(home).joinpath(*location.skills_dir) / name


def detected_locations(
    home: Path | None = None,
    *,
    which: Callable[[str], str | None] | None = None,
) -> list[Location]:
    """Locations whose CLI is on PATH or has its config directory."""
    root = _home(home)
    which = which or shutil.which
    found = []
    for location in LOCATIONS:
        if any(which(name) for name in location.commands) or any(
            root.joinpath(*parts).is_dir() for parts in location.config_dirs
        ):
            found.append(location)
    return found


def skill_version(text: str) -> tuple[int, int, int] | None:
    """Frontmatter ``version: "X.Y.Z"``, or None when that line is absent or not X.Y.Z."""
    match = _VERSION.search(text)
    if not match:
        return None
    parsed = _PARTS.fullmatch(match.group(1))
    if not parsed:
        return None
    return int(parsed.group(1)), int(parsed.group(2)), int(parsed.group(3))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hashes(files: Mapping[str, bytes]) -> dict[str, str]:
    return {name: _sha256(data) for name, data in sorted(files.items())}


def _manifest_bytes(files: Mapping[str, bytes], version: str) -> bytes:
    document = {"version": version, "files": _hashes(files)}
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _manifest_hashes(directory: Path) -> dict[str, str] | None:
    """File hashes plai recorded for this copy, or None without a valid manifest.

    Reads the current ``{"files": {path: sha256}}`` form and the older
    ``{"sha256": ...}`` form, which covered SKILL.md only.
    """
    try:
        data = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    files = data.get("files")
    if isinstance(files, dict) and files and all(
        isinstance(key, str) and isinstance(value, str) for key, value in files.items()
    ):
        return dict(files)
    if isinstance(data.get("sha256"), str):
        return {"SKILL.md": data["sha256"]}
    return None


def _inspect(directory: Path) -> tuple[str, str, dict[str, bytes] | None]:
    """``(state, detail, files)`` for one copy, with no source to compare.

    ``state`` is MISSING, USER_OWNED, or CURRENT meaning "plai wrote this
    and nobody changed it". Anything else with a SKILL.md comes back as
    ``ADOPT`` with its files, for the caller to compare with the source.
    """
    if directory.is_symlink():
        return USER_OWNED, f"symlink to {os.readlink(directory)}", None
    if directory.exists() and not directory.is_dir():
        return USER_OWNED, "not a directory", None
    skill_md = directory / "SKILL.md"
    if not skill_md.exists() and not skill_md.is_symlink():
        if directory.exists() and any(directory.iterdir()):
            return USER_OWNED, "directory has files but no SKILL.md", None
        return MISSING, "", None
    if skill_md.is_symlink() or not skill_md.is_file():
        return USER_OWNED, "SKILL.md is not a regular file", None
    try:
        files = _skill_files(directory)
    except SkillError as exc:
        return USER_OWNED, str(exc), None
    recorded = _manifest_hashes(directory)
    if recorded is not None and recorded == _hashes(files):
        return CURRENT, "", files
    detail = "no plaibook manifest" if recorded is None else "edited since plai wrote it"
    return ADOPT, detail, files


def _copy_status(directory: Path, source: Mapping[str, bytes]) -> tuple[str, str]:
    """State of one ``plai`` copy, before any write."""
    state, detail, files = _inspect(directory)
    if state in (MISSING, USER_OWNED):
        return state, detail
    if state == CURRENT:
        return (CURRENT, "") if files == source else (STALE, "differs from this install")
    # A copy identical to this install has nothing of the user's in it, so
    # plai takes it over and writes a fresh manifest. This also repairs a
    # sync that wrote the files but failed before writing the manifest.
    if files == source:
        return ADOPT, "matches this install, " + (
            "no manifest" if detail == "no plaibook manifest" else "manifest out of date"
        )
    return USER_OWNED, detail


def _write_copy(directory: Path, source: Mapping[str, bytes], manifest: bytes) -> None:
    """Replace ``directory`` with the source files and a manifest.

    Only called on a copy that is missing or that plai owns. The new copy is
    built in a hidden sibling folder and swapped in, so an interrupted sync
    leaves the old copy, no copy, or the new one, never a mix that would
    read as hand-edited.
    """
    parent = directory.parent
    parent.mkdir(parents=True, exist_ok=True)
    _remove_staging(directory)
    staging = Path(tempfile.mkdtemp(dir=parent, prefix=f".{directory.name}{_STAGING}"))
    retired = None
    try:
        # The manifest goes in first: it marks the folder as plai's if the
        # sync stops part way through.
        (staging / MANIFEST_NAME).write_bytes(manifest)
        for name, data in source.items():
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        if directory.exists():
            retired = Path(tempfile.mkdtemp(dir=parent, prefix=f".{directory.name}{_RETIRED}"))
            retired.rmdir()
            directory.rename(retired)
        staging.rename(directory)
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)
        if retired is not None and retired.exists() and not directory.exists():
            try:
                retired.rename(directory)
            except OSError:
                pass
        raise
    if retired is not None:
        shutil.rmtree(retired, ignore_errors=True)


def _remove_staging(directory: Path, *, now: float | None = None) -> None:
    """Remove hidden folders an interrupted sync of ``directory`` left behind.

    A folder is removed only when plai made it (it is empty or holds a
    regular manifest file) and it is old enough that no running sync is
    still using it. Anything else with a matching name is left alone.
    """
    now = time.time() if now is None else now
    for prefix in (_STAGING, _RETIRED):
        for leftover in directory.parent.glob(f".{directory.name}{prefix}*"):
            if leftover.is_symlink() or not leftover.is_dir():
                continue
            try:
                if now - leftover.stat().st_mtime < _LEFTOVER_AGE_SECONDS:
                    continue
                manifest = leftover / MANIFEST_NAME
                plai_made = not any(leftover.iterdir()) or (
                    manifest.is_file() and not manifest.is_symlink()
                )
            except OSError:
                continue
            if plai_made:
                shutil.rmtree(leftover, ignore_errors=True)


def _old_copies(
    location: Location, home: Path | None, *, write: bool, new_ok: bool
) -> list[TargetStatus]:
    """Copies under an old skill name in this location's folder."""
    results = []
    for name in OLD_SKILL_NAMES:
        directory = skill_dir(location, home, name)
        if not directory.exists() and not directory.is_symlink():
            continue
        state, detail, _ = _inspect(directory)
        if state == MISSING:
            continue
        if state != CURRENT:
            reason = detail or "not written by plai"
            results.append(
                TargetStatus(
                    location.key,
                    location.label,
                    directory,
                    LEFTOVER,
                    f"old name, {reason}; agents load it as a second skill. Remove it.",
                )
            )
            continue
        if not (write and new_ok):
            results.append(
                TargetStatus(
                    location.key,
                    location.label,
                    directory,
                    OLD_COPY,
                    f"plai's copy under the old name; removed once the {SKILL_NAME} copy is installed",
                )
            )
            continue
        try:
            shutil.rmtree(directory)
        except OSError as exc:
            results.append(TargetStatus(location.key, location.label, directory, ERROR, str(exc)))
            continue
        results.append(
            TargetStatus(location.key, location.label, directory, MIGRATED, f"removed; replaced by {SKILL_NAME}")
        )
    return results


def sync_skill(
    home: Path | None = None,
    *,
    write: bool = True,
    locations: list[Location] | None = None,
) -> list[TargetStatus]:
    """Bring each detected location in line with this install's skill.

    With ``write=False`` nothing changes and each status says what a sync
    would find. Copies plai does not own are never replaced.
    """
    try:
        source, version = _bundled()
    except (SkillError, OSError) as exc:
        return [TargetStatus("bundled", "bundled skill", Path("share") / "skills" / SKILL_NAME, ERROR, str(exc))]
    manifest = _manifest_bytes(source, version)

    # A skills directory that is itself a symlink is used only when it points
    # at another location's real skills directory (agy's linked to Claude's,
    # for example). A link anywhere else, such as a checkout or a dotfiles
    # repo, is the user's, and plai does not write through it.
    real = {
        skill_dir(other, home).parent.resolve(): other
        for other in LOCATIONS
        if not skill_dir(other, home).parent.is_symlink()
    }
    results: list[TargetStatus] = []
    seen: dict[Path, Location] = {}
    for location in detected_locations(home) if locations is None else locations:
        directory = skill_dir(location, home)
        parent = directory.parent.resolve()
        if directory.parent.is_symlink() and parent not in real:
            results.append(
                TargetStatus(
                    location.key,
                    location.label,
                    directory,
                    USER_OWNED,
                    f"{directory.parent} is a symlink to {os.readlink(directory.parent)}",
                )
            )
            continue
        if parent in seen:
            results.append(
                TargetStatus(
                    location.key,
                    location.label,
                    directory,
                    SHARED,
                    f"reads {seen[parent].label}'s copy (same folder)",
                )
            )
            continue
        seen[parent] = location
        state, detail = _copy_status(directory, source)
        if write and state in (MISSING, STALE, ADOPT):
            try:
                _write_copy(directory, source, manifest)
                state = UPDATED if state == STALE else INSTALLED
                detail = ""
            except (OSError, SkillError) as exc:
                state, detail = ERROR, str(exc)
        results.append(TargetStatus(location.key, location.label, directory, state, detail))
        results.extend(_old_copies(location, home, write=write, new_ok=state in _OK))
    return results


def _line(item: TargetStatus) -> str:
    text = f"  {item.label}: {item.state} ({item.path})"
    if item.detail:
        text += f": {item.detail}"
    return text


def print_results(results: list[TargetStatus], *, stderr: TextIO, quiet_ok: bool = False) -> None:
    for item in results:
        if quiet_ok and item.state in (CURRENT, SHARED):
            continue
        stderr.write(_line(item) + "\n")
    if any(item.state == USER_OWNED for item in results):
        stderr.write(
            "  plai leaves copies it did not write alone. Remove one to let plai manage it.\n"
        )


def setting(vars_data: Mapping[str, object]) -> str | None:
    """``enabled``, ``disabled``, or None when unset or unrecognized."""
    value = str(vars_data.get(SETTING) or "").strip().lower()
    return value if value in (ENABLED, DISABLED) else None


def ask_to_enable(
    locations: list[Location],
    *,
    home: Path | None = None,
    stdin: TextIO,
    stderr: TextIO,
) -> bool:
    """Ask once whether to install the skill for the detected CLIs."""
    stderr.write("plai can install its skill for the agent CLIs on this machine:\n")
    for location in locations:
        stderr.write(f"  {location.label}: {skill_dir(location, home)}\n")
    stderr.write(
        f"Saved as {SETTING} in vars.yml; plai update keeps it current. Install it? [Y/n] "
    )
    stderr.flush()
    try:
        line = stdin.readline()
    except EOFError:
        return False
    if not line:
        # End of input (Ctrl-D or a closed stdin) is not consent.
        return False
    return line.strip().lower() in ("", "y", "yes")


def sync_to_stderr(home: Path | None = None, *, stderr: TextIO | None = None) -> int:
    """Sync and print what changed. Exit 1 when a location is not in sync."""
    stderr = sys.stderr if stderr is None else stderr
    try:
        results = sync_skill(home)
    except OSError as exc:
        stderr.write(f"Could not install the plai skill: {exc}\n")
        return 1
    if any(item.state not in (CURRENT, SHARED) for item in results):
        stderr.write("plai skill:\n")
        print_results(results, stderr=stderr, quiet_ok=True)
    return 0 if all(item.state in _OK for item in results) else 1


def stale_copies(home: Path | None = None) -> list[TargetStatus]:
    """plai's own copies that a sync would change. Never writes."""
    try:
        return [item for item in sync_skill(home, write=False) if item.state in (STALE, OLD_COPY)]
    except OSError as exc:
        print(f"Could not check the plai skill copies: {exc}", file=sys.stderr)
        return []
