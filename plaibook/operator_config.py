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

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Mapping

import yaml

from plaibook.config import FAMILIES, SECRET_NAME, ConfigError, load_vars, unknown_provider_message, vars_path

# Settings that take one value; add would turn them into a list.
SINGLE_VALUE = frozenset({"agent_family", "review_log_retention_days", "plai_skill", "review_output_base"})
_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HIDDEN = "(hidden: the name looks secret)"


def check_key(key: str) -> None:
    if not _KEY.fullmatch(key):
        raise ConfigError(f"{key!r} is not a setting name. Use letters, digits and underscores.")


def check_not_secret(key: str) -> None:
    if SECRET_NAME.search(key):
        raise ConfigError(
            f"{key} looks like a secret. Keep secrets in the environment, not in vars.yml, "
            "which plai prints and copies."
        )


def parse_value(text: str) -> Any:
    """A YAML scalar: true, 14, 0.5, openai. Lists and mappings are refused."""
    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"cannot read {text!r} as a value: {exc}") from exc
    if value is None:
        raise ConfigError("an empty value would unset the setting. Use plai config remove KEY.")
    if isinstance(value, (dict, list)):
        raise ConfigError("set takes one value. For a list, use plai config add KEY VALUE once per item.")
    return value


def validate(key: str, value: Any) -> None:
    if key == "agent_family" and value not in FAMILIES:
        raise ConfigError(unknown_provider_message(value))
    if key == "review_log_retention_days":
        from plaibook.retention import retention_days

        try:
            retention_days({key: value}, {})
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc


def masked_settings(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: HIDDEN if SECRET_NAME.search(str(key)) else masked_settings(item) for key, item in value.items()}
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
    if value == HIDDEN:
        return HIDDEN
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
    return "\n".join(f"{key}: {_flow(value)}" for key, value in masked_settings(dict(settings)).items())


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


def set_value(key: str, text: str, *, env: Mapping[str, str] | None = None) -> tuple[Path, Any]:
    check_key(key)
    check_not_secret(key)
    value = parse_value(text)
    validate(key, value)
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
    if key in SINGLE_VALUE:
        raise ConfigError(f"{key} takes one value. Use plai config set {key} VALUE.")
    value = parse_value(text)
    settings = load_vars(env=env)
    current = settings.get(key, [])
    if not isinstance(current, list):
        raise ConfigError(f"{key} is {type(current).__name__}, not a list. Use plai config set {key} VALUE.")
    if any(_same(item, value) for item in current):
        return vars_path(env=env), current, False
    settings[key] = [*current, value]
    return write_vars(settings, env=env), settings[key], True


def remove_value(key: str, text: str | None = None, *, env: Mapping[str, str] | None = None) -> tuple[Path, bool]:
    """Unset KEY, or remove one item from a list setting. Returns the path and whether it changed."""
    check_key(key)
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
