# -*- coding: utf-8 -*-
"""``plai config``: read and change the operator settings in vars.yml.

The file is ``$XDG_CONFIG_HOME/ansible-plaibook/vars.yml`` (default
``~/.config/ansible-plaibook/vars.yml``). review.yml loads it, and
``-e`` extra-vars still win over it.

- ``list`` prints every setting. A setting whose name looks secret is
  never printed, at any depth.
- ``set KEY VALUE`` stores one value. VALUE is read as YAML, so ``true``,
  ``14`` and ``openai`` become a boolean, a number and a string.
- ``add KEY VALUE`` appends VALUE to a list setting, creating the list.
- ``remove KEY`` unsets KEY. ``remove KEY VALUE`` removes VALUE from a list.

A secret does not belong in this file, so ``set`` and ``add`` refuse a
secret-looking name. Writing the file drops YAML comments.
"""

from __future__ import annotations

import contextlib
import fcntl
import functools
import json
import os
import re
import tempfile
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterator, Mapping

import yaml

from plaibook.config import FAMILIES, ConfigError, is_secret_name, load_vars, vars_path

# Settings that take one value; add would turn them into a list.
SINGLE_VALUE = frozenset({"agent_family", "review_log_retention_days", "plai_skill", "review_output_base"})
_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HIDDEN = "(hidden: the name looks secret)"


def check_key(key: str) -> None:
    if not _KEY.fullmatch(key):
        raise ConfigError(f"{key!r} is not a setting name. Use letters, digits and underscores.")


def check_not_secret(key: str) -> None:
    if is_secret_name(key):
        raise ConfigError(
            f"{key} looks like a secret. Keep secrets in the environment, not in vars.yml, "
            "which plai prints and copies."
        )


def parse_value(text: str) -> Any:
    """A YAML scalar: true, 14, 0.5, openai. Lists and mappings are refused."""
    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError:
        raise ConfigError("cannot read the value as YAML. Quote it, for example 'a: b'.") from None
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ConfigError("an empty value would unset the setting. Use plai config remove KEY.")
    if isinstance(value, (dict, list)):
        raise ConfigError("set takes one value. For a list, use plai config add KEY VALUE once per item.")
    return value


def validate(key: str, value: Any) -> None:
    if key == "agent_family" and value not in FAMILIES:
        # The rejected value is not repeated: it may be a mistyped credential.
        raise ConfigError(f"agent_family must be one of: {', '.join(FAMILIES)}.")
    if key == "review_log_retention_days":
        from plaibook.retention import retention_days

        try:
            retention_days({key: value}, {})
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc


# list shows a value only for a setting plaibook defines: a top-level name in
# the review role's defaults or review.yml's play vars, or one of these. Any other key, including an
# unknown review_* name, is listed with its value hidden: name patterns
# alone kept missing new ways to spell a credential.
# plai's own settings, and ones review.yml reads that the role does not default.
_SHOWN_KEYS = frozenset(
    {
        "agent_family",
        "plai_skill",
        "use_sandbox",
        "post_results",
        "cleanup_sandbox_onfail",
        "review_log_retention_days",
    }
)
HIDDEN_UNKNOWN = "(hidden: not a known plaibook setting)"
_PLAIN_KEY = re.compile(r"[A-Za-z0-9_.-]{1,200}")
_DEFAULTS = Path("roles") / "review" / "defaults" / "main.yml"


@functools.lru_cache(maxsize=1)
def declared_settings() -> Mapping[str, Any]:
    """Settings plaibook defines and their defaults, from the role defaults and review.yml's play vars."""
    from plaibook.playbook import PLAYBOOK_NAME, PlaybookNotFoundError, find_playbook_root

    try:
        root = find_playbook_root()
    except PlaybookNotFoundError:  # no playbook tree: only the fixed names
        return {}
    try:
        defaults = yaml.safe_load((root / _DEFAULTS).read_text(encoding="utf-8"))
        plays = yaml.safe_load((root / PLAYBOOK_NAME).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read plaibook's own settings list: {exc}") from exc
    if not isinstance(defaults, dict) or not isinstance(plays, list):
        raise ConfigError(
            "cannot read plaibook's own settings list: the review role defaults must be a mapping "
            "and review.yml a list of plays."
        )
    declared: dict[str, Any] = {}
    for play in plays:
        play_vars = play.get("vars") if isinstance(play, dict) else None
        if isinstance(play_vars, dict):
            declared.update((str(key), value) for key, value in play_vars.items())
    # Role defaults go last on purpose: they hold the typed value add_value checks,
    # where a play var is often a template string.
    declared.update((str(key), value) for key, value in defaults.items())
    return MappingProxyType(declared)


def known_settings() -> frozenset[str]:
    """Setting names plaibook defines, read from this install's role defaults and review.yml."""
    return _SHOWN_KEYS | frozenset(declared_settings())


def shown(key: object) -> bool:
    text = str(key)
    return text in known_settings() and not is_secret_name(text)


def _key_text(key: object) -> str:
    """A key as printable text: control characters in a key never reach the terminal."""
    text = str(key)
    return text if _PLAIN_KEY.fullmatch(text) else json.dumps(text, ensure_ascii=True)


def masked_top_level(settings: Mapping[str, Any]) -> dict[str, Any]:
    return {key: masked_settings(value) if shown(key) else HIDDEN_UNKNOWN for key, value in settings.items()}


def masked_settings(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: HIDDEN if is_secret_name(key) else masked_settings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [masked_settings(item) for item in value]
    return value


def _flow(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    if value in (HIDDEN, HIDDEN_UNKNOWN):
        return value
    if isinstance(value, str):
        # Quote a string that YAML would read back as something else
        # ("true", "14", "a: b"), so the listing shows what is stored.
        try:
            plain = yaml.safe_load(value) == value and "\n" not in value and value.strip() == value
        except yaml.YAMLError:
            plain = False
        return value if plain and value else json.dumps(value, ensure_ascii=False)
    return yaml.safe_dump(value, default_flow_style=True, width=10**6).strip()


def render(settings: Mapping[str, Any]) -> str:
    """One line per setting; a list or mapping as one line of YAML flow style."""
    return "\n".join(f"{_key_text(key)}: {_flow(value)}" for key, value in masked_top_level(dict(settings)).items())


def write_vars(settings: Mapping[str, Any], *, path: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """Replace vars.yml with *settings*. Atomic, and private when created."""
    target = path if path is not None else vars_path(env=env)
    # A dotfile manager often makes vars.yml a symlink. Write the file it
    # points to, so the link stays and its target gets the change.
    target = Path(os.path.realpath(target))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = os.stat(target).st_mode & 0o777 if target.exists() else 0o600
        fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                if settings:
                    yaml.safe_dump(dict(settings), handle, sort_keys=False, default_flow_style=False)
            os.chmod(temporary, mode)
            os.replace(temporary, target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise ConfigError(f"cannot write {target}: {exc}. Check permissions on the config directory.") from exc
    return target


def check_known(key: str) -> None:
    """set and add change only settings plaibook defines."""
    if key not in known_settings():
        raise ConfigError(
            f"{key} is not a plaibook setting. plai config changes only settings the review "
            "role or plai defines; pass anything else with -e."
        )


@contextlib.contextmanager
def _locked(env: Mapping[str, str] | None) -> Iterator[None]:
    """Hold vars.yml.lock for one whole read-modify-write, so two plai config runs do not lose a change."""
    target = Path(os.path.realpath(vars_path(env=env)))
    lock = target.with_name(target.name + ".lock")
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
    except OSError as exc:
        raise ConfigError(f"cannot lock {lock}: {exc}") from exc
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def set_value(key: str, text: str, *, env: Mapping[str, str] | None = None) -> tuple[Path, Any]:
    check_key(key)
    check_not_secret(key)
    check_known(key)
    value = parse_value(text)
    validate(key, value)
    with _locked(env):
        settings = load_vars(env=env)
        settings[key] = value
        return write_vars(settings, env=env), value


def _same(left: Any, right: Any) -> bool:
    """Equal and the same type: True is not 1, and 1 is not 1.0."""
    return type(left) is type(right) and left == right


def add_value(key: str, text: str, *, env: Mapping[str, str] | None = None) -> tuple[Path, list, bool]:
    """Append to a list setting. Returns the path, the list, and whether it changed."""
    check_key(key)
    check_not_secret(key)
    check_known(key)
    if key in SINGLE_VALUE:
        raise ConfigError(f"{key} takes one value. Use plai config set {key} VALUE.")
    value = parse_value(text)
    with _locked(env):
        settings = load_vars(env=env)
        if key in settings:
            current = settings[key]
        elif isinstance(declared_settings().get(key), list):
            current = []
        else:
            raise ConfigError(f"{key} is not a list setting. Use plai config set {key} VALUE.")
        if not isinstance(current, list):
            raise ConfigError(f"{key} is {type(current).__name__}, not a list. Use plai config set {key} VALUE.")
        if any(_same(item, value) for item in current):
            return vars_path(env=env), current, False
        settings[key] = [*current, value]
        return write_vars(settings, env=env), settings[key], True


def remove_value(key: str, text: str | None = None, *, env: Mapping[str, str] | None = None) -> tuple[Path, bool]:
    """Unset KEY, or remove one item from a list setting. Returns the path and whether it changed."""
    check_key(key)
    with _locked(env):
        settings = load_vars(env=env)
        if key not in settings:
            return vars_path(env=env), False
        if text is None:
            del settings[key]
            return write_vars(settings, env=env), True
        current = settings[key]
        if not isinstance(current, list):
            raise ConfigError(f"{key} is not a list. plai config remove {key} unsets it.")
        value = parse_value(text)
        if not any(_same(item, value) for item in current):
            return vars_path(env=env), False
        position = next(index for index, item in enumerate(current) if _same(item, value))
        settings[key] = current[:position] + current[position + 1 :]
        return write_vars(settings, env=env), True
