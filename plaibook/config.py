# -*- coding: utf-8 -*-
"""Operator XDG config for plaibook (not committed; extra-vars still win)."""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import sys
from pathlib import Path
from typing import Any, Iterator, Mapping, TextIO

import yaml

CONFIG_DIRNAME = "ansible-plaibook"
VARS_NAME = "vars.yml"
FAMILIES = ("claude", "gemini", "openai", "claude_cli", "xai")
# Providers that used to exist. Named in the error so a saved vars.yml
# that still selects one says why it stopped working.
REMOVED_FAMILIES = ("cursor",)


def unknown_provider_message(name: object, where: str = "") -> str:
    """Error text for an agent_family that is not in FAMILIES."""
    location = f" in {where}" if where else ""
    message = f"unknown provider {name!r}{location}; choose one of: {', '.join(FAMILIES)}"
    if str(name).strip().lower() in REMOVED_FAMILIES:
        message += f". The {str(name).strip().lower()} provider was removed from plaibook."
    return message


# A setting whose name matches is never printed by plai config and is left
# out of the vars.yml copy plai review --ee gives the container. It goes by
# name only. "token" must be a whole word (between _, . or -) or start or end
# the name (githubAccessToken), so max_tokens settings still show.
SECRET_NAME = re.compile(
    r"(?i)(api[_.-]?key|access[_.-]?key|private[_.-]?key|secret|password|passwd|passphrase|credential"
    r"|bearer|cookie|session|auth(?:orization)?(?:[_.-]|$)|(?:^|[_.-])token(?:[_.-]|$)|token$|^token)"
)
# camelCase names: githubTokenValue, myApiKey, dbPassword, SSHKey.
_CAMEL_SECRET = re.compile(
    r"[A-Za-z0-9](?:Token|Secret|Password|Passwd|Passphrase|Credential|Cookie|Session|Bearer|Auth"
    r"|Key)(?![a-z])"
)
# All-capitals names with no separator before the word: SSHKEY, GITHUBTOKENS, DEPLOYAUTHHEADER.
_UPPER_SECRET = re.compile(r"[A-Z0-9](?:TOKEN|KEY|AUTH)")
# A plural "tokens" word (github_tokens) is secret, unless the word before it
# counts tokens: max_tokens, input_tokens and cache_read_tokens are numbers.
_TOKEN_COUNT_WORDS = frozenset(
    {"max", "min", "num", "new", "budget", "context", "output", "completion", "input", "cached", "prompt",
     "reasoning", "thinking", "total", "read", "write"}
)
# These words count tokens only after the word given: cache_read_tokens, max_new_tokens.
_COUNT_ONLY_AFTER = {"read": {"cache"}, "write": {"cache"}, "new": {"max", "min"}}


_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _secret_tokens_word(text: str) -> bool:
    spaced = _CAMEL_BOUNDARY.sub("_", text)  # githubTokens -> github_Tokens, maxNewTokens -> max_New_Tokens
    words = re.split(r"[_.-]", spaced.lower())
    for index, word in enumerate(words):
        if word != "tokens":
            continue
        before = words[index - 1] if index else ""
        if before not in _TOKEN_COUNT_WORDS:
            return True
        if before in _COUNT_ONLY_AFTER and (index < 2 or words[index - 2] not in _COUNT_ONLY_AFTER[before]):
            return True  # registry_read_tokens and new_tokens are credentials
    return False


# A bare "key" word: github_key, ssh-key, deploy.key.
_KEY_WORD = re.compile(r"(?i)(?:^|[_.-])keys?(?:[_.-]|$)")


def is_secret_name(name: object) -> bool:
    """True when a setting's name looks like it holds a secret."""
    text = str(name)
    patterns = (SECRET_NAME, _CAMEL_SECRET, _UPPER_SECRET, _KEY_WORD)
    if any(pattern.search(text) for pattern in patterns):
        return True
    return _secret_tokens_word(text)


class ConfigError(Exception):
    """Operator vars.yml could not be read or parsed."""
# xAI's OpenAI-compatible API. grok-4.7 is a live model id; Luna is not.
XAI_BASE_URL = "https://api.x.ai/v1"
XAI_DEFAULT_MODEL = "grok-4.7"
_CREDENTIAL_ENV = {
    "claude": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "claude_cli": "CLAUDE_CODE_OAUTH_TOKEN",
    "xai": "GROK_API_KEY",
}


def vars_path(*, env: Mapping[str, str] | None = None, home: Path | None = None) -> Path:
    environ = os.environ if env is None else env
    xdg = (environ.get("XDG_CONFIG_HOME") or "").strip()
    if xdg:
        base = Path(xdg).expanduser()
    else:
        base = Path(home if home is not None else Path.home()) / ".config"
    return base / CONFIG_DIRNAME / VARS_NAME


def load_vars(*, path: Path | None = None, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    target = path if path is not None else vars_path(env=env)
    if not target.is_file():
        return {}
    try:
        loaded = yaml.safe_load(target.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read {target}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"cannot decode {target}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(
            f"cannot parse {target}: {exc}. Fix the YAML or delete the file and re-run."
        ) from exc
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ConfigError(
            f"{target} must be a YAML mapping or empty, not {type(loaded).__name__}. "
            "Replace it with a mapping or delete the file and re-run."
        )
    return dict(loaded)


@contextlib.contextmanager
def vars_lock(target: Path) -> Iterator[None]:
    """Hold vars.yml.lock for one whole read-modify-write, so two writers do not lose a change."""
    resolved = Path(os.path.realpath(target))
    lock = resolved.with_name(resolved.name + ".lock")
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
    except OSError as exc:
        raise ConfigError(f"cannot write {target}: cannot lock {lock.name}: {exc}") from exc
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def save_vars(
    updates: Mapping[str, Any],
    *,
    path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    target = path if path is not None else vars_path(env=env)
    with vars_lock(target):
        current = load_vars(path=target)
        current.update(dict(updates))
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                yaml.safe_dump(current, sort_keys=False, default_flow_style=False),
                encoding="utf-8",
            )
        except OSError as exc:
            raise ConfigError(
                f"cannot write {target}: {exc}. Check permissions on the config directory."
            ) from exc
    return target


def _env_value(environ: Mapping[str, str], key: str) -> str:
    return (environ.get(key) or "").strip()


def xai_key_present(env: Mapping[str, str] | None = None) -> bool:
    """True when an xAI key is available for the OpenAI-compatible client."""
    environ = os.environ if env is None else env
    return bool(_env_value(environ, "XAI_API_KEY") or _env_value(environ, "GROK_API_KEY"))


def openai_key_present(env: Mapping[str, str] | None = None) -> bool:
    environ = os.environ if env is None else env
    return bool(_env_value(environ, "OPENAI_API_KEY") or _env_value(environ, "ANSIBLE_OPENAI_API_KEY"))


def xai_is_openai_credential(env: Mapping[str, str] | None = None) -> bool:
    """True when the OpenAI-compatible path should call xAI, not OpenAI.

    An explicit OpenAI key keeps the hosted OpenAI default. XAI_API_KEY or
    GROK_API_KEY alone selects grok-4.7 at https://api.x.ai/v1.
    """
    return xai_key_present(env) and not openai_key_present(env)


def credential_present(family: str, env: Mapping[str, str] | None = None) -> bool:
    environ = os.environ if env is None else env
    key = _CREDENTIAL_ENV.get(family)
    if family == "gemini":
        return bool((environ.get("GEMINI_API_KEY") or environ.get("GOOGLE_API_KEY") or "").strip())
    if family == "openai":
        return openai_key_present(environ) or xai_key_present(environ)
    if family == "xai":
        return xai_key_present(environ)
    if not key:
        return False
    return bool((environ.get(key) or "").strip())


def default_family(env: Mapping[str, str] | None = None) -> str:
    environ = os.environ if env is None else env
    for family in FAMILIES:
        if credential_present(family, environ):
            return family
    return "claude"


def parse_family(raw: str) -> str | None:
    text = (raw or "").strip().lower()
    if not text:
        return None
    if text.isdigit():
        index = int(text)
        if 1 <= index <= len(FAMILIES):
            return FAMILIES[index - 1]
        return None
    if text in FAMILIES:
        return text
    return None


def prompt_family(
    *,
    stdin: TextIO,
    stderr: TextIO,
    env: Mapping[str, str] | None = None,
    default: str | None = None,
) -> str:
    environ = os.environ if env is None else env
    chosen_default = default or default_family(environ)
    stderr.write("Select a review provider (saved to ~/.config/ansible-plaibook/vars.yml):\n")
    for index, family in enumerate(FAMILIES, start=1):
        mark = "  (credential detected)" if credential_present(family, environ) else ""
        stderr.write(f"  {index}) {family}{mark}\n")
    stderr.write(f"Provider [{chosen_default}]: ")
    stderr.flush()
    try:
        typed = stdin.readline()
    except EOFError:
        typed = ""
    parsed = parse_family(typed)
    return parsed or chosen_default


def persist_family(family: str, *, env: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if env is None else env
    current = load_vars(env=env)
    payload = {"agent_family": family}
    if family == "openai" and xai_is_openai_credential(environ):
        if not current.get("review_openai_model"):
            payload["review_openai_model"] = XAI_DEFAULT_MODEL
        if not current.get("openai_base_url"):
            payload["openai_base_url"] = XAI_BASE_URL
    return save_vars(payload, env=env)


def openshell_available(python: str | None = None) -> bool:
    import importlib.util

    if python and Path(python).resolve() != Path(sys.executable).resolve():
        return False
    return importlib.util.find_spec("openshell") is not None


def running_inside_openshell(
    env: Mapping[str, str] | None = None,
    *,
    jwt_path: Path | None = None,
) -> bool:
    """True when this process is already an OpenShell sandbox.

    Nested `use_sandbox=true` would create a second sandbox via the gateway.
    Isolation is already in place; skip that unless the operator passes
    --sandbox.

    OPENSHELL_ENDPOINT, OPENSHELL_SANDBOX, and OPENSHELL_SANDBOX_ID are
    caller-controlled strings. Only the in-guest JWT marker is treated
    as containment.
    """
    marker = jwt_path if jwt_path is not None else Path("/etc/openshell/auth/sandbox.jwt")
    return marker.is_file()


def resolve_family(
    *,
    cli_family: str | None,
    stdin: TextIO,
    stderr: TextIO,
    env: Mapping[str, str] | None = None,
    interactive: bool | None = None,
) -> str | None:
    """Pick agent_family for this machine. None means leave it to Ansible."""
    environ = os.environ if env is None else env
    if cli_family:
        family = parse_family(cli_family)
        if family is None:
            raise ValueError(unknown_provider_message(cli_family))
        persist_family(family, env=environ)
        stderr.write(f"Saved provider {family} to {vars_path(env=environ)}\n")
        return family

    configured = load_vars(env=environ).get("agent_family")
    if configured not in (None, ""):
        if parse_family(str(configured)) is None:
            raise ConfigError(unknown_provider_message(configured, str(vars_path(env=environ))))
        return None
    env_family = (environ.get("ANSIBLE_REVIEW_AGENT_FAMILY") or "").strip()
    if env_family:
        if parse_family(env_family) is None:
            raise ConfigError(unknown_provider_message(env_family, "ANSIBLE_REVIEW_AGENT_FAMILY"))
        return None

    tty = stdin.isatty() if interactive is None else interactive
    if tty:
        family = prompt_family(stdin=stdin, stderr=stderr, env=environ)
        persist_family(family, env=environ)
        stderr.write(f"Saved provider {family} to {vars_path(env=environ)}\n")
        return family

    if xai_is_openai_credential(environ):
        family = "openai"
        persist_family(family, env=environ)
        stderr.write(
            "No TTY; using openai (XAI_API_KEY or GROK_API_KEY is set, "
            f"model {XAI_DEFAULT_MODEL}). Saved to {vars_path(env=environ)}\n"
        )
        return family
    return None
