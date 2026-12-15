"""Dry-run sync planning: what would change in a target if the selected issues were synchronized.

Implements steps 2-4 of the synchronization contract (docs/github-action.md): normalize, resolve mapping and
deduplicate with stable keys, plan against the last known target state. This release never applies a plan;
`dry_run` is always true and there is no write path. Deletions are never planned: a mapped item that is no
longer selected is reported as "orphaned" for a human to decide.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from .inventory import SCHEMA as INVENTORY_SCHEMA
from .inventory import SCHEMA_VERSION as INVENTORY_VERSION

SCHEMA = "esyncbridge-plan"
SCHEMA_VERSION = 1
MAPPING_SCHEMA = "esyncbridge-mapping"
DEFAULT_ORIGIN_LABEL = "esyncbridge-synced"
SOURCE_FIELDS = ("title", "state", "labels", "assignees", "milestone", "is_bug", "html_url", "number")
TARGET_TYPES = ("jira", "gitlab", "github", "linear", "azure-boards", "servicenow", "generic")


class MappingError(ValueError):
    pass


def load_mapping(data: Any, where: str = "mapping") -> dict[str, Any]:
    """Validate a mapping document and fill defaults. Raises MappingError with a precise message."""
    if not isinstance(data, dict) or data.get("schema") != MAPPING_SCHEMA:
        raise MappingError(f"{where}: expected an object with \"schema\": \"{MAPPING_SCHEMA}\"")
    if data.get("version") != 1:
        raise MappingError(f"{where}: unsupported mapping version {data.get('version')!r} (this release reads 1)")
    target = data.get("target")
    if not isinstance(target, dict) or not isinstance(target.get("name"), str) or not target["name"].strip():
        raise MappingError(f"{where}: target.name is required")
    if target.get("type", "generic") not in TARGET_TYPES:
        raise MappingError(f"{where}: target.type must be one of {', '.join(TARGET_TYPES)}")
    if data.get("write_enabled", False):
        raise MappingError(f"{where}: write_enabled is not supported in this release; plans are dry-run only")
    source = data.get("source") or {}
    if not isinstance(source, dict):
        raise MappingError(f"{where}: source must be an object")
    states = source.get("states", ["open"])
    if not isinstance(states, list) or not set(states) <= {"open", "closed"} or not states:
        raise MappingError(f"{where}: source.states must be a non-empty list of \"open\"/\"closed\"")
    fields = data.get("fields") or {"title": "summary", "state": "status", "labels": "labels"}
    if not isinstance(fields, dict) or not fields:
        raise MappingError(f"{where}: fields must map source fields to target field names")
    bad = sorted(set(fields) - set(SOURCE_FIELDS))
    if bad:
        raise MappingError(f"{where}: unknown source field(s) {bad}; allowed: {', '.join(SOURCE_FIELDS)}")
    if any(not isinstance(v, str) or not v.strip() for v in fields.values()):
        raise MappingError(f"{where}: every target field name must be a non-empty string")
    if len(set(fields.values())) != len(fields):
        raise MappingError(f"{where}: two source fields map to the same target field")

    def str_list(key: str) -> list[str]:
        val = source.get(key, [])
        if not isinstance(val, list) or not all(isinstance(v, str) for v in val):
            raise MappingError(f"{where}: source.{key} must be a list of strings")
        return [v.lower() for v in val]

    return {
        "schema": MAPPING_SCHEMA, "version": 1,
        "target": {"name": target["name"].strip(), "type": target.get("type", "generic"),
                   **{k: v for k, v in target.items() if k in ("project", "url")}},
        "source": {"states": states, "bugs_only": bool(source.get("bugs_only", False)),
                   "include_labels": str_list("include_labels"), "exclude_labels": str_list("exclude_labels"),
                   "include_bots": bool(source.get("include_bots", False))},
        "origin_label": str(data.get("origin_label", DEFAULT_ORIGIN_LABEL)).lower(),
        "fields": fields,
    }


def source_key(repository_id: Any, issue_id: Any) -> str:
    return f"github:{repository_id}:issue:{issue_id}"


def _selected(issue: dict[str, Any], m: dict[str, Any]) -> bool:
    src = m["source"]
    labels = {lbl.lower() for lbl in issue["labels"]}
    if m["origin_label"] in labels:  # created by a sync: never echo it back (loop prevention)
        return False
    if issue["state"] not in src["states"]:
        return False
    if src["bugs_only"] and not issue["is_bug"]:
        return False
    if not src["include_bots"] and issue.get("author_is_bot"):
        return False
    if src["include_labels"] and not labels & set(src["include_labels"]):
        return False
    return not (src["exclude_labels"] and labels & set(src["exclude_labels"]))


def _digest(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def build_plan(inventory: dict[str, Any], mapping: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    if inventory.get("schema") != INVENTORY_SCHEMA:
        raise MappingError("plan input is not an eSyncBridge inventory file")
    if inventory.get("version") != INVENTORY_VERSION:
        raise MappingError(f"inventory version {inventory.get('version')!r} is not supported by this release "
                           f"(reads {INVENTORY_VERSION})")
    target = mapping["target"]["name"]
    known: dict[str, Any] = (state.get("mappings") or {}).get(target, {})
    ops: list[dict[str, Any]] = []
    counts = {"create": 0, "update": 0, "unchanged": 0, "orphaned": 0}
    for snap in inventory["repositories"]:
        repo = snap["repository"]
        if "issues" in snap.get("unavailable", {}) or "issues" not in snap.get("sections", []):
            continue
        complete = not snap.get("incremental_since") and "issues" not in snap.get("truncated", [])
        seen: set[str] = set()
        for issue in snap["issues"]:
            key = source_key(repo["id"], issue["id"])
            if not _selected(issue, mapping):
                continue
            seen.add(key)
            desired = {dst: issue.get(src) for src, dst in mapping["fields"].items()}
            digest = _digest(desired)
            prior = known.get(key)
            source = {"repository": repo["full_name"], "number": issue["number"], "url": issue["html_url"]}
            op_key = hashlib.sha256(f"{target}\n{key}\n{digest}".encode()).hexdigest()[:32]
            if prior is None:
                ops.append({"op": "create", "source_key": key, "idempotency_key": op_key, "source": source,
                            "fields": desired})
                counts["create"] += 1
            elif prior.get("hash") != digest:
                before = prior.get("fields") or {}
                changed = sorted(k for k in desired if before.get(k) != desired[k]) if before else sorted(desired)
                ops.append({"op": "update", "source_key": key, "idempotency_key": op_key, "source": source,
                            "target_id": prior.get("target_id"), "fields": desired, "changed": changed})
                counts["update"] += 1
            else:
                counts["unchanged"] += 1
        if complete:  # only a full read can prove a mapped item is gone from the selection
            prefix = f"github:{repo['id']}:issue:"
            for key, prior in sorted(known.items()):
                if key.startswith(prefix) and key not in seen:
                    ops.append({"op": "orphaned", "source_key": key, "target_id": prior.get("target_id"),
                                "note": "no longer selected or no longer exists; not deleted (deletes are never "
                                        "propagated)"})
                    counts["orphaned"] += 1
    return {
        "schema": SCHEMA, "version": SCHEMA_VERSION, "dry_run": True,
        "target": mapping["target"], "generated_from": inventory.get("generated_at"),
        "summary": counts, "operations": ops,
    }
