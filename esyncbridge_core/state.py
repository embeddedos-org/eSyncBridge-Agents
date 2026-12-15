"""Customer-owned state: a small JSON file the organization keeps wherever it already approves storage.

It holds incremental checkpoints and (from the first write-enabled release) source-to-target mappings. It never
holds credentials. A file written by a newer release is refused rather than rewritten, so a downgrade cannot
silently drop data; writes go to a temporary file first and are swapped in atomically.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from typing import Any

SCHEMA = "esyncbridge-state"
SCHEMA_VERSION = 1
_SECRET_HINTS = ("token", "secret", "password", "private_key", "api_key", "authorization")


class StateError(ValueError):
    pass


def new_state() -> dict[str, Any]:
    return {"schema": SCHEMA, "version": SCHEMA_VERSION, "repositories": {}, "mappings": {}}


def load_state(path: str | None) -> dict[str, Any]:
    if not path or not os.path.exists(path):
        return new_state()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except ValueError as e:
        raise StateError(f"{path} is not valid JSON: {e}") from e
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise StateError(f"{path} is not an eSyncBridge state file (expected schema {SCHEMA!r})")
    version = data.get("version")
    if not isinstance(version, int) or version < 1:
        raise StateError(f"{path} has an invalid version {version!r}")
    if version > SCHEMA_VERSION:
        raise StateError(f"{path} was written by a newer release (state version {version}; this release reads up "
                         f"to {SCHEMA_VERSION}). Upgrade the action instead of downgrading.")
    for key in ("repositories", "mappings"):
        if not isinstance(data.setdefault(key, {}), dict):
            raise StateError(f"{path}: {key!r} must be an object")
    _validate(data, path)
    return data


def _validate(data: dict[str, Any], path: str) -> None:
    """Check the structure and that no credential-like field crept in. Map keys (repository names such as
    huggingface/tokenizers, target names, source keys) are data, so only field names are checked."""
    for top in data:
        _check_field(top, path, "")
    for repo, entry in data["repositories"].items():
        where = f"repositories[{repo!r}]"
        if not isinstance(entry, dict):
            raise StateError(f"{path}: {where} must be an object")
        _check_fields(entry, path, where)
        if "repository_id" in entry and not isinstance(entry["repository_id"], (int, type(None))):
            raise StateError(f"{path}: {where}.repository_id must be a number")
        checkpoint = entry.get("checkpoint", {})
        if not isinstance(checkpoint, dict):
            raise StateError(f"{path}: {where}.checkpoint must be an object")
        since = checkpoint.get("issues_updated_since")
        if since is not None and not isinstance(since, str):
            raise StateError(f"{path}: {where}.checkpoint.issues_updated_since must be a string or null")
    for target, records in data["mappings"].items():
        if not isinstance(records, dict):
            raise StateError(f"{path}: mappings[{target!r}] must be an object")
        for key, record in records.items():
            where = f"mappings[{target!r}][{key!r}]"
            if not isinstance(record, dict):
                raise StateError(f"{path}: {where} must be an object")
            for field in record:  # record["fields"] holds the customer's target field names: data, not checked
                _check_field(field, path, where + ".")


def _check_field(name: Any, path: str, where: str) -> None:
    if isinstance(name, str) and any(h in name.lower() for h in _SECRET_HINTS):
        raise StateError(f"{path}: field {where + name!r} looks like a credential; state files must not hold "
                         "secrets (keep them in your secret store)")


def _check_fields(obj: Any, path: str, where: str) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            _check_field(k, path, where + ".")
            _check_fields(v, path, f"{where}.{k}")
    elif isinstance(obj, list):
        for v in obj:
            _check_fields(v, path, where)


def save_state(path: str, state: dict[str, Any]) -> None:
    _validate(state, path)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".esyncbridge-state-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def repo_checkpoint(state: dict[str, Any], full_name: str) -> str | None:
    entry = state["repositories"].get(full_name.lower()) or {}
    return (entry.get("checkpoint") or {}).get("issues_updated_since")


def record_checkpoint(state: dict[str, Any], full_name: str, repository_id: int | None, since: str | None,
                      now: datetime | None = None) -> None:
    key = full_name.lower()
    entry = state["repositories"].setdefault(key, {})
    if repository_id is not None:
        previous = entry.get("repository_id")
        if previous is not None and previous != repository_id:
            raise StateError(f"{full_name} now has repository id {repository_id}, but the state file recorded "
                             f"{previous}. The repository was deleted and recreated or renamed over; refusing to "
                             "reuse its checkpoint. Remove its entry from the state file to start fresh.")
        entry["repository_id"] = repository_id
    entry.setdefault("checkpoint", {})["issues_updated_since"] = since
    entry["updated_at"] = (now or datetime.now(UTC)).isoformat().replace("+00:00", "Z")
