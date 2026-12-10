# -*- coding: utf-8 -*-
"""Provider SDK install: skip when the hashed pin is present, pip --require-hashes otherwise."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from plaibook import provider_sdk
from plaibook.pip_hashed import hashed_requirements
from plaibook.provider_sdk import (
    FAMILY_HASHED_FILE,
    FAMILY_REQUIREMENTS,
    ProviderSdkError,
    ensure_provider_sdk,
)


@pytest.fixture(autouse=True)
def _provider_interpreter_has_pip(monkeypatch):
    monkeypatch.setattr("plaibook.pip_hashed.python_has_pip", lambda _python: True)


# Captured before the autouse stub below replaces it.
_real_interpreter_facts = provider_sdk._interpreter_facts


@pytest.fixture(autouse=True)
def _no_interpreter_probe(monkeypatch):
    """Most tests count subprocess calls. The facts probe has its own tests."""
    monkeypatch.setattr("plaibook.provider_sdk._interpreter_facts", lambda _python: {})


def test_unknown_family_is_noop(monkeypatch):
    calls = []
    monkeypatch.setattr("plaibook.provider_sdk.subprocess.run", lambda *a, **k: calls.append(a))
    ensure_provider_sdk(None)
    ensure_provider_sdk("no_such_family")
    assert calls == []


def test_claude_cli_installs_the_agent_sdk_from_the_claude_hashed_file(monkeypatch):
    recorded = []
    state = {"n": 0}

    def fake_satisfied(_py, mod, dist, _expected, _env=None):
        state["n"] += 1
        assert (mod, dist) == ("claude_agent_sdk", "claude-agent-sdk")
        return state["n"] > 1

    def fake_run(cmd, **kwargs):
        recorded.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("plaibook.provider_sdk._requirement_satisfied", fake_satisfied)
    monkeypatch.setattr("plaibook.provider_sdk.interpreter_is_externally_managed", lambda *_a: False)
    monkeypatch.setattr("plaibook.provider_sdk.subprocess.run", fake_run)
    ensure_provider_sdk("claude_cli", stderr=None)
    assert len(recorded) == 1
    assert "--require-hashes" in recorded[0]
    assert recorded[0][-2:] == ["-r", str(hashed_requirements("claude-requirements.txt"))]


def test_skips_pip_when_pin_is_present(monkeypatch):
    calls = []
    monkeypatch.setattr("plaibook.provider_sdk._requirement_satisfied", lambda *_a: True)
    monkeypatch.setattr("plaibook.provider_sdk.subprocess.run", lambda *a, **k: calls.append(a))
    ensure_provider_sdk("openai")
    assert calls == []


def test_installs_missing_openai_from_hashed_file(monkeypatch):
    recorded = []
    present = {"n": 0}

    def fake_satisfied(*_a):
        present["n"] += 1
        return present["n"] > 1

    def fake_run(cmd, **kwargs):
        recorded.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("plaibook.provider_sdk._requirement_satisfied", fake_satisfied)
    monkeypatch.setattr("plaibook.provider_sdk.subprocess.run", fake_run)
    ensure_provider_sdk("openai", stderr=None)
    assert recorded[0][1:4] == ["-m", "pip", "install"]
    assert "--require-hashes" in recorded[0]
    assert recorded[0][-2:] == ["-r", str(hashed_requirements("openai-requirements.txt"))]
    assert all(not arg.startswith("openai>") for arg in recorded[0])


def test_installs_claude_hashed_file_when_either_dist_missing(monkeypatch):
    recorded = []
    state = {"n": 0}

    def fake_satisfied(*_a):
        state["n"] += 1
        return state["n"] > 2

    def fake_run(cmd, **kwargs):
        recorded.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("plaibook.provider_sdk._requirement_satisfied", fake_satisfied)
    monkeypatch.setattr("plaibook.provider_sdk.subprocess.run", fake_run)
    ensure_provider_sdk("claude", stderr=None)
    assert recorded[0][1:4] == ["-m", "pip", "install"]
    assert "--require-hashes" in recorded[0]
    assert recorded[0][-1].endswith("claude-requirements.txt")
    assert all("anthropic[" not in arg and not arg.startswith("claude-agent-sdk>") for arg in recorded[0])


def test_installs_when_importable_but_wrong_version(monkeypatch):
    from plaibook.pip_hashed import pinned_versions

    recorded = []
    pin = pinned_versions("openai-requirements.txt")["openai"]
    versions = {"openai": "0.28.1"}

    def fake_run(cmd, **kwargs):
        recorded.append(list(cmd))
        versions["openai"] = pin
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("plaibook.provider_sdk._module_present", lambda _py, _name: True)
    monkeypatch.setattr("plaibook.provider_sdk._dist_version", lambda _py, dist: versions.get(dist))
    monkeypatch.setattr("plaibook.provider_sdk.subprocess.run", fake_run)
    ensure_provider_sdk("openai", stderr=None)
    assert recorded
    assert "--require-hashes" in recorded[0]


def test_in_range_sdk_does_not_pip_install(monkeypatch):
    from plaibook.pip_hashed import pinned_versions

    pin = pinned_versions("openai-requirements.txt")["openai"]
    recorded = []
    monkeypatch.setattr("plaibook.provider_sdk._module_present", lambda *_a: True)

    def version(_py, dist):
        return pin if dist == "openai" else None

    monkeypatch.setattr("plaibook.provider_sdk._dist_version", version)
    monkeypatch.setattr("plaibook.provider_sdk.subprocess.run", lambda *a, **k: recorded.append(a))
    ensure_provider_sdk("openai", stderr=None)
    assert recorded == []


def test_externally_managed_interpreter_does_not_pip_install(monkeypatch):
    monkeypatch.setattr("plaibook.provider_sdk._requirement_satisfied", lambda *_a: False)
    monkeypatch.setattr("plaibook.provider_sdk.interpreter_is_externally_managed", lambda *_a: True)
    monkeypatch.setattr(
        "plaibook.provider_sdk.subprocess.run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("pip must not run")),
    )
    with pytest.raises(ProviderSdkError, match="pipx"):
        ensure_provider_sdk("openai", stderr=None)


def test_missing_pip_installs_with_uv(monkeypatch):
    recorded = []
    present = {"n": 0}

    def fake_satisfied(*_a):
        present["n"] += 1
        return present["n"] > 1

    def fake_run(cmd, **kwargs):
        recorded.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    import plaibook.pip_hashed as hashed

    monkeypatch.setattr(hashed, "python_has_pip", lambda _python: False)
    monkeypatch.setattr(hashed.shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None)
    monkeypatch.setattr("plaibook.provider_sdk.interpreter_is_externally_managed", lambda *_a: False)
    monkeypatch.setattr("plaibook.provider_sdk._requirement_satisfied", fake_satisfied)
    monkeypatch.setattr("plaibook.provider_sdk.subprocess.run", fake_run)
    ensure_provider_sdk("openai", "/opt/plaibook/bin/python", stderr=None)
    assert recorded[0][:6] == ["/usr/bin/uv", "pip", "install", "--no-config", "--python", "/opt/plaibook/bin/python"]
    assert "--require-hashes" in recorded[0]
    assert recorded[0][-2:] == ["-r", str(hashed_requirements("openai-requirements.txt"))]


def test_missing_pip_without_uv_does_not_ask_for_pip(monkeypatch):
    import plaibook.pip_hashed as hashed

    monkeypatch.setattr(hashed, "python_has_pip", lambda _python: False)
    monkeypatch.setattr(hashed.shutil, "which", lambda _name: None)
    monkeypatch.setattr("plaibook.provider_sdk._requirement_satisfied", lambda *_a: False)
    monkeypatch.setattr("plaibook.provider_sdk.interpreter_is_externally_managed", lambda *_a: False)
    with pytest.raises(ProviderSdkError, match="uv is not on PATH") as exc:
        ensure_provider_sdk("openai", "/opt/plaibook/bin/python")
    assert "install pip" not in str(exc.value).lower()


def test_pip_failure_surfaces(monkeypatch):
    monkeypatch.setattr("plaibook.provider_sdk._requirement_satisfied", lambda *_a: False)
    monkeypatch.setattr("plaibook.provider_sdk.interpreter_is_externally_managed", lambda *_a: False)
    monkeypatch.setattr(
        "plaibook.provider_sdk.subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="no matching distribution"),
    )
    with pytest.raises(ProviderSdkError, match="no matching distribution"):
        ensure_provider_sdk("openai")


def test_pip_install_holds_the_interpreter_lock(monkeypatch, tmp_path):
    import subprocess
    import sys

    import plaibook.provider_sdk as sdk

    real_run = subprocess.run
    monkeypatch.setattr(sdk, "last_run_dir", lambda home=None: tmp_path)
    monkeypatch.setattr(sdk, "interpreter_is_externally_managed", lambda *_a: False)
    state = {"checks": 0}

    def fake_satisfied(*_a):
        state["checks"] += 1
        return state["checks"] > 1

    held = []

    def fake_run(cmd, **kwargs):
        lock_path = sdk.provider_sdk_lock_path(sys.executable)
        probe = real_run(
            [
                sys.executable,
                "-c",
                (
                    "import fcntl, os, sys\n"
                    f"fd = os.open({str(lock_path)!r}, os.O_RDWR)\n"
                    "try:\n"
                    "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                    "except BlockingIOError:\n"
                    "    sys.exit(2)\n"
                    "else:\n"
                    "    sys.exit(0)\n"
                    "finally:\n"
                    "    os.close(fd)\n"
                ),
            ],
            check=False,
            timeout=5,
        )
        held.append(probe.returncode)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(sdk, "_requirement_satisfied", fake_satisfied)
    monkeypatch.setattr("plaibook.provider_sdk.subprocess.run", fake_run)
    ensure_provider_sdk("openai", stderr=None)
    assert held == [2]
    assert sdk.provider_sdk_lock_path(sys.executable).is_file()
    assert sdk.provider_sdk_lock_path("/usr/bin/python3") != sdk.provider_sdk_lock_path("/other/bin/python3")


def test_lock_path_follows_a_path_lookup(monkeypatch, tmp_path):
    import stat

    import plaibook.provider_sdk as sdk

    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "pybin"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(bindir))
    assert sdk.provider_sdk_lock_path("pybin") == sdk.provider_sdk_lock_path(str(exe.resolve()))


def test_hashed_files_pin_every_family_distribution():
    from plaibook.pip_hashed import pinned_versions

    for family, reqs in FAMILY_REQUIREMENTS.items():
        pins = pinned_versions(FAMILY_HASHED_FILE[family])
        for _mod, dist in reqs:
            assert dist.replace("_", "-").lower() in pins
            assert pins[dist.replace("_", "-").lower()]


def test_module_present_sees_a_package_installed_after_the_first_lookup(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    name = "plaibook_late_install_probe"
    assert provider_sdk._module_present(sys.executable, name) is False
    package = tmp_path / name
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    assert provider_sdk._module_present(sys.executable, name) is True


def test_interpreter_facts_describe_this_interpreter():
    facts = _real_interpreter_facts(sys.executable)
    assert facts["python_version"] == "%d.%d" % sys.version_info[:2]
    assert facts["purelib"]
    assert isinstance(facts["purelib_writable"], bool)
    assert isinstance(facts["user_site_writable"], bool)


def test_interpreter_facts_empty_when_the_probe_cannot_run(tmp_path):
    assert _real_interpreter_facts(str(tmp_path / "no-python")) == {}


def test_gemini_pin_follows_the_target_interpreter(monkeypatch):
    seen = []
    monkeypatch.setattr(
        "plaibook.provider_sdk._interpreter_facts",
        lambda _python: {"python_version": "3.10", "python_full_version": "3.10.14"},
    )

    def fake_satisfied(_py, _mod, dist, expected, env=None):
        seen.append((dist, expected, env))
        return True

    monkeypatch.setattr("plaibook.provider_sdk._requirement_satisfied", fake_satisfied)
    ensure_provider_sdk("gemini", "/opt/py310/bin/python", stderr=None)
    assert seen[0][0] == "google-genai"
    assert seen[0][1].startswith("2.")
    assert seen[0][2]["python_version"] == "3.10"


def test_in_range_check_skips_lines_for_another_python():
    py310 = {"python_version": "3.10", "python_full_version": "3.10.14"}
    py312 = {"python_version": "3.12", "python_full_version": "3.12.8"}
    from plaibook.pip_hashed import pinned_versions

    new = pinned_versions("gemini-requirements.txt", py312)["google-genai"]
    old = pinned_versions("gemini-requirements.txt", py310)["google-genai"]
    assert new != old
    assert provider_sdk._declared_range_allows("google-genai", new, py312)
    assert not provider_sdk._declared_range_allows("google-genai", new, py310)
    assert provider_sdk._declared_range_allows("google-genai", old, py310)


def test_unwritable_site_packages_fails_before_pip(monkeypatch):
    monkeypatch.setattr(
        "plaibook.provider_sdk._interpreter_facts",
        lambda _python: {
            "purelib": "/usr/local/lib/python3.12/site-packages",
            "purelib_writable": False,
            "user_site_writable": False,
            "uid": 1000,
        },
    )
    monkeypatch.setattr("plaibook.provider_sdk._requirement_satisfied", lambda *_a: False)
    monkeypatch.setattr("plaibook.provider_sdk.interpreter_is_externally_managed", lambda *_a: False)
    monkeypatch.setattr(
        "plaibook.provider_sdk.subprocess.run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("pip must not run")),
    )
    with pytest.raises(ProviderSdkError) as exc:
        ensure_provider_sdk("openai", "/usr/bin/python3", stderr=None)
    message = str(exc.value)
    assert "\n" not in message
    assert "uid 1000 cannot write to /usr/local/lib/python3.12/site-packages" in message
    assert "review_runtime_from_image=true" in message


def test_writable_user_site_still_runs_pip(monkeypatch):
    recorded = []
    state = {"n": 0}

    def fake_satisfied(*_a):
        state["n"] += 1
        return state["n"] > 1

    monkeypatch.setattr(
        "plaibook.provider_sdk._interpreter_facts",
        lambda _python: {"purelib_writable": False, "user_site_writable": True, "uid": 1000},
    )
    monkeypatch.setattr("plaibook.provider_sdk._requirement_satisfied", fake_satisfied)
    monkeypatch.setattr("plaibook.provider_sdk.interpreter_is_externally_managed", lambda *_a: False)
    monkeypatch.setattr(
        "plaibook.provider_sdk.subprocess.run",
        lambda cmd, **k: recorded.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    ensure_provider_sdk("openai", "/usr/bin/python3", stderr=None)
    assert len(recorded) == 1


def test_pip_success_without_change_names_the_cause(monkeypatch):
    monkeypatch.setattr(
        "plaibook.provider_sdk._interpreter_facts",
        lambda _python: {
            "purelib": "/usr/local/lib/python3.12/site-packages",
            "purelib_writable": False,
            "user_site_writable": True,
            "uid": 1000,
        },
    )
    monkeypatch.setattr("plaibook.provider_sdk._module_present", lambda *_a: True)
    monkeypatch.setattr("plaibook.provider_sdk._dist_version", lambda _py, dist: "0.28.1")
    monkeypatch.setattr("plaibook.provider_sdk.interpreter_is_externally_managed", lambda *_a: False)
    monkeypatch.setattr(
        "plaibook.provider_sdk.subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    with pytest.raises(ProviderSdkError) as exc:
        ensure_provider_sdk("openai", "/usr/bin/python3", stderr=None)
    message = str(exc.value)
    assert "\n" not in message
    assert "still has openai 0.28.1" in message
    assert "uid 1000 cannot write to /usr/local/lib/python3.12/site-packages" in message
    assert "review_runtime_from_image=true" in message
