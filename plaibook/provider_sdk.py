# -*- coding: utf-8 -*-
"""Install the Python SDK for the configured review provider.

aknochow.openai / claude / gemini import their SDKs in the same
interpreter that runs Ansible modules. A Python 3.10 ``plai`` re-execs
into ``~/.cache/ansible-plaibook/sandbox-runtime``, which only has
plaibook and OpenShell until this step runs.

Installs use checked-in hashed requirements (``plaibook/hashed/``) with
``pip install --require-hashes``. Pins stay inside the collection
ranges in ``execution-environment.yml``.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Mapping, TextIO

from packaging.requirements import Requirement

from plaibook.pip_hashed import HASHED_DIR, HashedInstallError, hashed_install_argv, pinned_versions
from plaibook.playbook import last_run_dir
from plaibook.runtime import interpreter_is_externally_managed

# (import-name, distribution-name). Import names are what find_spec must see.
FAMILY_REQUIREMENTS: dict[str, tuple[tuple[str, str], ...]] = {
    "openai": (("openai", "openai"),),
    "claude": (
        ("anthropic", "anthropic"),
        ("claude_agent_sdk", "claude-agent-sdk"),
    ),
    # aknochow.claude.agent drives the Claude Code CLI bundled in this wheel.
    "claude_cli": (("claude_agent_sdk", "claude-agent-sdk"),),
    "gemini": (("google.genai", "google-genai"),),
    "xai": (("xai_sdk", "xai-sdk"),),
}
FAMILY_HASHED_FILE: dict[str, str] = {
    "openai": "openai-requirements.txt",
    "claude": "claude-requirements.txt",
    "claude_cli": "claude-requirements.txt",
    "gemini": "gemini-requirements.txt",
    "xai": "xai-requirements.txt",
}
_FAMILY_IN: dict[str, str] = {
    "openai": "openai.in",
    "claude": "claude.in",
    "gemini": "gemini.in",
    "xai": "xai.in",
}


# One line for every way the install cannot change what the interpreter
# imports. The usual cause is an execution environment: the image's
# site-packages belong to root and the job runs as another uid.
RUNTIME_FROM_IMAGE_HINT = (
    "If this runs in the plaibook execution environment, the image already has the SDK: "
    "set review_runtime_from_image=true."
)


class ProviderSdkError(RuntimeError):
    """Could not put the provider SDK on this interpreter."""


def provider_sdk_lock_path(python: str) -> Path:
    """One lock file per interpreter. pip into that prefix is not concurrent-safe."""
    digest = hashlib.sha256(_resolved_python(python).encode("utf-8")).hexdigest()
    return last_run_dir() / f"provider-sdk-{digest}.lock"


@contextmanager
def _exclusive_provider_sdk_lock(python: str) -> Iterator[None]:
    """Serialize the check and pip install for one interpreter.

    POSIX ``fcntl.flock`` only. Windows is not a supported plaibook host.
    """
    lock_path = provider_sdk_lock_path(python)
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError as exc:
        raise ProviderSdkError(f"Cannot open provider SDK lock {lock_path}: {exc}") from exc
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as exc:
            raise ProviderSdkError(f"Cannot lock provider SDK install {lock_path}: {exc}") from exc
        yield
    finally:
        os.close(fd)


def _resolved_python(python: str) -> str:
    """Absolute path of the interpreter, including a bare name on PATH."""
    found = shutil.which(python)
    candidate = found or python
    try:
        return str(Path(candidate).resolve())
    except OSError:
        return candidate


def ensure_provider_sdk(
    family: str | None,
    python: str | None = None,
    *,
    stderr: TextIO | None = None,
) -> None:
    """pip-install missing or off-pin provider SDKs into ``python``."""
    key = (family or "").strip()
    requirements = FAMILY_REQUIREMENTS.get(key)
    hashed_file = FAMILY_HASHED_FILE.get(key)
    if not requirements or not hashed_file:
        return
    with _exclusive_provider_sdk_lock(python or sys.executable):
        _ensure_provider_sdk_locked(key, requirements, hashed_file, python, stderr=stderr)


def _ensure_provider_sdk_locked(
    key: str,
    requirements: tuple[tuple[str, str], ...],
    hashed_file: str,
    python: str | None,
    *,
    stderr: TextIO | None,
) -> None:
    exe = python or sys.executable
    facts = _interpreter_facts(exe)
    env = _marker_environment(facts)
    try:
        pins = pinned_versions(hashed_file, env)
    except OSError as exc:
        raise ProviderSdkError(f"cannot read hashed provider requirements: {exc}") from exc
    missing: list[tuple[str, str, str]] = []
    for mod, dist in requirements:
        expected = pins.get(_normalize_dist(dist))
        if expected is None:
            raise ProviderSdkError(f"{hashed_file} has no pin for {dist}")
        if not _requirement_satisfied(exe, mod, dist, expected, env):
            missing.append((mod, dist, expected))
    if not missing:
        return
    label = ", ".join(f"{dist}=={ver}" for _mod, dist, ver in missing)
    if interpreter_is_externally_managed(exe):
        raise ProviderSdkError(
            f"{label} is not installed for {exe}. "
            "Reinstall plaibook with pipx (or into a virtualenv) so the SDK is part of the install."
        )
    if _cannot_write(facts):
        raise ProviderSdkError(
            f"{label} is not installed for {exe}, and uid {facts.get('uid')} cannot write to "
            f"{facts.get('purelib')} or a user site-packages. {RUNTIME_FROM_IMAGE_HINT}"
        )
    out = stderr if stderr is not None else sys.stderr
    out.write(f"Installing {key} provider SDK ({label}) for {exe}…\n")
    out.flush()
    try:
        argv = hashed_install_argv(exe, hashed_file)
    except HashedInstallError as exc:
        raise ProviderSdkError(str(exc)) from exc
    except OSError as exc:
        raise ProviderSdkError(f"cannot read hashed provider requirements: {exc}") from exc
    install = _run(argv, timeout=300)
    if install.returncode != 0:
        detail = ((install.stderr or install.stdout or "").strip() or install.returncode)
        if isinstance(detail, str) and len(detail) > 2000:
            detail = detail[-2000:]
        raise ProviderSdkError(f"pip install --require-hashes -r {hashed_file} failed: {detail}")
    still = [
        (dist, ver)
        for _mod, dist, ver in missing
        if not _requirement_satisfied(exe, _mod, dist, ver, env)
    ]
    if still:
        found = ", ".join(f"{dist} {_dist_version(exe, dist) or 'not importable'} (pin {ver})" for dist, ver in still)
        if facts.get("purelib_writable") is False:
            cause = f"uid {facts.get('uid')} cannot write to {facts.get('purelib')}, so pip did not replace it"
        else:
            cause = "pip did not change what this interpreter imports"
        raise ProviderSdkError(
            f"pip install finished but {exe} still has {found}: {cause}. {RUNTIME_FROM_IMAGE_HINT}"
        )


# Runs in the target interpreter, which may not have packaging installed.
_FACTS_PROBE = """
import json, os, platform, site, sys, sysconfig

def writable(path):
    while path and not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return bool(path) and os.access(path, os.W_OK)

purelib = sysconfig.get_paths()["purelib"]
user_site = site.getusersitepackages() if site.ENABLE_USER_SITE else ""
print(json.dumps({
    "python_version": "%d.%d" % sys.version_info[:2],
    "python_full_version": platform.python_version(),
    "purelib": purelib,
    "purelib_writable": writable(purelib),
    "user_site_writable": bool(user_site) and writable(user_site),
    "uid": os.getuid(),
}))
"""


def _interpreter_facts(python: str) -> dict:
    """Version and site-packages facts for the interpreter pip will install into.

    Empty when the probe cannot run. Callers then use this interpreter's
    marker values and skip the writability check.
    """
    try:
        completed = _run([python, "-c", _FACTS_PROBE], timeout=60)
        if completed.returncode != 0:
            return {}
        text = completed.stdout
        lines = text.strip().splitlines()
        facts = json.loads(lines[-1]) if lines else {}
    except (ProviderSdkError, ValueError, OSError):
        return {}
    return facts if isinstance(facts, dict) else {}


def _marker_environment(facts: Mapping[str, object]) -> dict[str, str] | None:
    keys = ("python_version", "python_full_version")
    if not all(isinstance(facts.get(k), str) for k in keys):
        return None
    return {k: str(facts[k]) for k in keys}


def _cannot_write(facts: Mapping[str, object]) -> bool:
    """True only when the probe saw neither site-packages nor a user site as writable."""
    return facts.get("purelib_writable") is False and facts.get("user_site_writable") is False


def _normalize_dist(name: str) -> str:
    return name.replace("_", "-").lower()


def _declared_range_allows(dist_name: str, installed: str, env: Mapping[str, str] | None = None) -> bool:
    """True when the installed version is inside the family ``*.in`` range.

    A line whose environment marker does not hold for ``env`` is skipped.
    """
    want = _normalize_dist(dist_name)
    for filename in _FAMILY_IN.values():
        path = HASHED_DIR / filename
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            req = Requirement(line)
            if _normalize_dist(req.name) != want:
                continue
            if req.marker is not None and not req.marker.evaluate(dict(env) if env else None):
                continue
            if not req.specifier:
                return True
            return req.specifier.contains(installed, prereleases=True)
    return False


def _requirement_satisfied(
    python: str,
    import_name: str,
    dist_name: str,
    expected: str | None,
    env: Mapping[str, str] | None = None,
) -> bool:
    if not expected:
        return False
    if not _module_present(python, import_name):
        return False
    installed = _dist_version(python, dist_name)
    if not installed:
        return False
    if installed == expected:
        return True
    return _declared_range_allows(dist_name, installed, env)


def _module_present(python: str, name: str) -> bool:
    probe = (
        "import importlib.util, sys\n"
        f"sys.exit(0 if importlib.util.find_spec({name!r}) else 1)\n"
    )
    if _same_executable(python):
        import importlib
        import importlib.util

        # A pip install in this process leaves the import finders' caches stale.
        importlib.invalidate_caches()
        return importlib.util.find_spec(name) is not None
    completed = _run([python, "-c", probe], timeout=60)
    return completed.returncode == 0


def _dist_version(python: str, dist_name: str) -> str | None:
    if _same_executable(python):
        from importlib.metadata import PackageNotFoundError, version

        try:
            return version(dist_name)
        except PackageNotFoundError:
            return None
    probe = (
        "from importlib.metadata import PackageNotFoundError, version\n"
        "import sys\n"
        "try:\n"
        f"    print(version({dist_name!r}))\n"
        "except PackageNotFoundError:\n"
        "    sys.exit(1)\n"
    )
    completed = _run([python, "-c", probe], timeout=60)
    if completed.returncode != 0:
        return None
    lines = completed.stdout.strip().splitlines()
    return lines[-1] if lines else None


def _same_executable(python: str) -> bool:
    from pathlib import Path

    try:
        return Path(python).resolve() == Path(sys.executable).resolve()
    except OSError:
        return python == sys.executable


def _run(argv: list[str], *, timeout: int) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            argv,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProviderSdkError(f"command timed out after {timeout}s: {' '.join(argv[:4])}") from exc
    except OSError as exc:
        raise ProviderSdkError(f"cannot run {argv[0]}: {exc}") from exc
