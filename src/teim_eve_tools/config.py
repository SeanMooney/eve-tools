from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .errors import EveToolsError


def config_dir() -> Path:
    override = os.environ.get("EVE_TOOLS_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "eve-tools"


def resolve_client_id(explicit: str | None) -> str | None:
    configured = explicit or os.environ.get("EVE_CLIENT_ID")
    if configured:
        return configured
    path = Path(".env")
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise EveToolsError(f"Could not read {path}: {exc}") from exc
    client_id = None
    for number, line in enumerate(lines, 1):
        assignment = re.match(r"^\s*(?:export\s+)?EVE_CLIENT_ID\s*=\s*(.*)$", line)
        if assignment is None:
            continue
        try:
            values = shlex.split(assignment[1], comments=True)
        except ValueError:
            values = [None, None]
        if len(values) > 1:
            raise EveToolsError(f"Invalid EVE_CLIENT_ID assignment in {path} at line {number}.")
        client_id = values[0] if values else None
    return client_id


def token_path() -> Path:
    return config_dir() / "tokens.json"


def _registry() -> dict[str, Any]:
    path = token_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "default": None, "characters": {}}
    except (json.JSONDecodeError, OSError) as exc:
        raise EveToolsError(f"Could not read token file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise EveToolsError(f"Invalid token file {path}")
    if "characters" not in data:
        if "version" in data:
            raise EveToolsError(f"Invalid token file {path}")
        key = str(data.get("character_id", "legacy"))
        return {"version": 1, "default": key, "characters": {key: data}}
    if data.get("version") != 1 or not isinstance(data["characters"], dict):
        raise EveToolsError(f"Unsupported token file format in {path}")
    return data


def _select(registry, character: str | int | None) -> str:
    records = registry["characters"]
    if not records:
        raise EveToolsError("Not authenticated. Run `eve-tools auth login` first.")
    if character is None:
        return registry["default"]
    query = str(character)
    if query in records:
        return query
    matches = [key for key, tokens in records.items()
               if (tokens.get("character_name") or "").casefold() == query.casefold()]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise EveToolsError(f"Multiple saved logins match {query!r}. Use a character ID.")
    raise EveToolsError(f"No saved login matches {query!r}. Run `eve-tools auth list` to see saved characters.")


def load_tokens(character: str | int | None = None) -> dict[str, Any]:
    registry = _registry()
    return registry["characters"][_select(registry, character)]


def list_characters() -> list[dict[str, Any]]:
    registry = _registry()
    fields = ("character_id", "character_name", "scope", "expires_at")
    return [dict({field: tokens.get(field) for field in fields}, default=key == registry["default"])
            for key, tokens in registry["characters"].items()]


@contextmanager
def _edit_registry():
    directory = config_dir()
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
        fd = os.open(directory / "tokens.lock", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "wb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield _registry()
    except OSError as exc:
        raise EveToolsError(f"Could not update token store: {exc}") from exc


def _write_registry(registry):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=config_dir(),
                                     prefix=".tokens-", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(registry, handle, indent=2)
            handle.close()
            os.replace(temporary, token_path())
        finally:
            temporary.unlink(missing_ok=True)


def save_tokens(tokens: dict[str, Any]) -> None:
    key = str(tokens.get("character_id", "legacy"))
    with _edit_registry() as registry:
        registry["characters"][key] = tokens
        registry["default"] = key
        _write_registry(registry)


def refresh_tokens(character, exchange, *, expires_before):
    # Serialize refreshes so a concurrent run cannot rotate the same refresh token twice.
    with _edit_registry() as registry:
        key = _select(registry, character)
        tokens = registry["characters"][key]
        if int(tokens.get("expires_at", 0)) <= expires_before:
            exchange(tokens)
            _write_registry(registry)
        return tokens


def remove_character(character: str | int | None = None) -> dict[str, Any] | None:
    with _edit_registry() as registry:
        if not registry["characters"] and character is None:
            return None
        key = _select(registry, character)
        tokens = registry["characters"].pop(key)
        if registry["default"] == key:
            registry["default"] = next(reversed(registry["characters"]), None)
        if registry["characters"]:
            _write_registry(registry)
        else:
            token_path().unlink()
        return tokens


def use_character(character: str | int) -> dict[str, Any]:
    with _edit_registry() as registry:
        key = _select(registry, character)
        registry["default"] = key
        _write_registry(registry)
        return registry["characters"][key]
