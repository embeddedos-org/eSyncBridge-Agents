"""esyncbridge_core.plan and .state: dry-run planning rules and the customer-owned state file."""
import json
import os

import pytest

from esyncbridge_core import plan as planmod
from esyncbridge_core.plan import MappingError, build_plan, load_mapping, source_key
from esyncbridge_core.state import (
    StateError,
    load_state,
    new_state,
    record_checkpoint,
    repo_checkpoint,
    save_state,
)


def mapping(**over):
    doc = {"schema": "esyncbridge-mapping", "version": 1, "target": {"name": "jira-ENG", "type": "jira"},
           "source": {"states": ["open"]}, "fields": {"title": "summary", "labels": "labels"}}
    doc.update(over)
    return load_mapping(doc)


def iss(n, *, state="open", labels=(), bug=False, bot=False):
    return {"id": 100 + n, "number": n, "title": f"T{n}", "state": state, "labels": list(labels), "is_bug": bug,
            "author_is_bot": bot, "html_url": f"https://github.com/o/r/issues/{n}", "assignees": [],
            "milestone": None}


def inventory(issues, **snap):
    return {"schema": "esyncbridge-inventory", "version": 1, "generated_at": "g",
            "repositories": [{"repository": {"full_name": "o/r", "id": 42}, "sections": ["issues"],
                              "issues": issues, "unavailable": {}, "truncated": [], "incremental_since": None,
                              **snap}]}


def ops(plan, kind):
    return [o for o in plan["operations"] if o["op"] == kind]


def test_new_items_are_planned_as_creates_with_stable_keys():
    p = build_plan(inventory([iss(1), iss(2)]), mapping(), new_state())
    assert p["dry_run"] is True and p["summary"] == {"create": 2, "update": 0, "unchanged": 0, "orphaned": 0}
    first = ops(p, "create")[0]
    assert first["source_key"] == "github:42:issue:101"
    assert first["fields"] == {"summary": "T1", "labels": []}
    again = build_plan(inventory([iss(1), iss(2)]), mapping(), new_state())
    assert [o["idempotency_key"] for o in again["operations"]] == [o["idempotency_key"] for o in p["operations"]]


def _known(plan_op, **extra):
    return {"target_id": "ENG-1", "hash": planmod._digest(plan_op["fields"]), "fields": plan_op["fields"], **extra}


def test_unchanged_update_and_orphan_detection():
    first = build_plan(inventory([iss(1), iss(2), iss(3)]), mapping(), new_state())
    state = new_state()
    state["mappings"]["jira-ENG"] = {o["source_key"]: _known(o) for o in first["operations"]}
    changed = iss(2)
    changed["title"] = "T2 renamed"
    p = build_plan(inventory([iss(1), changed]), mapping(), state)
    assert p["summary"] == {"create": 0, "update": 1, "unchanged": 1, "orphaned": 1}
    upd = ops(p, "update")[0]
    assert upd["changed"] == ["summary"] and upd["target_id"] == "ENG-1"
    assert ops(p, "orphaned")[0]["source_key"] == source_key(42, 103)


def test_orphans_are_not_reported_from_partial_reads():
    first = build_plan(inventory([iss(1), iss(2)]), mapping(), new_state())
    state = new_state()
    state["mappings"]["jira-ENG"] = {o["source_key"]: _known(o) for o in first["operations"]}
    incremental = build_plan(inventory([iss(1)], incremental_since="2026-12-01"), mapping(), state)
    truncated = build_plan(inventory([iss(1)], truncated=["issues"]), mapping(), state)
    assert incremental["summary"]["orphaned"] == 0 and truncated["summary"]["orphaned"] == 0


def test_selection_rules():
    issues = [iss(1, labels=("bug",), bug=True), iss(2, state="closed", bug=True), iss(3, bot=True, bug=True),
              iss(4, labels=("wontfix",), bug=True), iss(5, labels=("esyncbridge-synced",), bug=True), iss(6)]
    m = mapping(source={"states": ["open"], "bugs_only": True, "exclude_labels": ["WontFix"]})
    assert [o["source"]["number"] for o in build_plan(inventory(issues), m, new_state())["operations"]] == [1]
    m = mapping(source={"states": ["open", "closed"], "include_labels": ["bug"], "include_bots": True})
    assert [o["source"]["number"] for o in build_plan(inventory(issues), m, new_state())["operations"]] == [1]
    m = mapping(source={"states": ["open"], "include_bots": True})
    assert [o["source"]["number"] for o in build_plan(inventory(issues), m, new_state())["operations"]] == [1, 3, 4, 6]


def test_repositories_without_readable_issues_are_skipped():
    inv = inventory([iss(1)], unavailable={"issues": "403"})
    assert build_plan(inv, mapping(), new_state())["operations"] == []
    inv = inventory([iss(1)], sections=["pulls"])
    assert build_plan(inv, mapping(), new_state())["operations"] == []


def test_plan_rejects_non_inventory_input():
    with pytest.raises(MappingError, match="not an eSyncBridge inventory"):
        build_plan({"schema": "other"}, mapping(), new_state())


@pytest.mark.parametrize("change,message", [
    ({"schema": "x"}, "schema"),
    ({"version": 2}, "unsupported mapping version"),
    ({"target": {}}, "target.name"),
    ({"target": {"name": "t", "type": "myspace"}}, "target.type"),
    ({"write_enabled": True}, "dry-run only"),
    ({"source": {"states": ["merged"]}}, "source.states"),
    ({"source": {"states": []}}, "source.states"),
    ({"source": "open"}, "source must be an object"),
    ({"source": {"exclude_labels": "bug"}}, "exclude_labels"),
    ({"fields": {"body": "description"}}, "unknown source field"),
    ({"fields": {"title": ""}}, "non-empty string"),
    ({"fields": {"title": "x", "state": "x"}}, "same target field"),
])
def test_mapping_validation(change, message):
    doc = {"schema": "esyncbridge-mapping", "version": 1, "target": {"name": "t"}, **change}
    with pytest.raises(MappingError, match=message):
        load_mapping(doc)


def test_mapping_defaults():
    m = load_mapping({"schema": "esyncbridge-mapping", "version": 1, "target": {"name": " t ", "project": "P",
                                                                                "secret_field": "dropped"}})
    assert m["target"] == {"name": "t", "type": "generic", "project": "P"}
    assert m["fields"] == {"title": "summary", "state": "status", "labels": "labels"}
    assert m["source"]["states"] == ["open"] and m["origin_label"] == "esyncbridge-synced"


# ---- state file --------------------------------------------------------------------------------------------------

def test_missing_state_file_starts_fresh(tmp_path):
    assert load_state(str(tmp_path / "none.json")) == new_state()
    assert load_state(None) == new_state()


def test_state_round_trip_is_atomic_and_leaves_no_temp_files(tmp_path):
    path = str(tmp_path / "sub" / "state.json")
    st = new_state()
    record_checkpoint(st, "O/R", 42, "2026-12-01T00:00:00Z")
    save_state(path, st)
    assert os.listdir(tmp_path / "sub") == ["state.json"]
    loaded = load_state(path)
    assert repo_checkpoint(loaded, "o/r") == "2026-12-01T00:00:00Z"
    assert loaded["repositories"]["o/r"]["repository_id"] == 42


def test_state_refuses_newer_version_and_foreign_files(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"schema": "esyncbridge-state", "version": 99}))
    with pytest.raises(StateError, match="newer release"):
        load_state(str(p))
    p.write_text(json.dumps({"schema": "something-else", "version": 1}))
    with pytest.raises(StateError, match="not an eSyncBridge state file"):
        load_state(str(p))
    p.write_text("{nope")
    with pytest.raises(StateError, match="not valid JSON"):
        load_state(str(p))
    p.write_text(json.dumps({"schema": "esyncbridge-state", "version": 0}))
    with pytest.raises(StateError, match="invalid version"):
        load_state(str(p))
    p.write_text(json.dumps({"schema": "esyncbridge-state", "version": 1, "mappings": []}))
    with pytest.raises(StateError, match="must be an object"):
        load_state(str(p))


def test_state_rejects_credentials(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"schema": "esyncbridge-state", "version": 1,
                             "repositories": {"o/r": {"api_token": "ghp_x"}}}))
    with pytest.raises(StateError, match="looks like a credential"):
        load_state(str(p))
    st = new_state()
    st["mappings"]["t"] = {"k": {"Password": "x"}}
    with pytest.raises(StateError):
        save_state(str(tmp_path / "out.json"), st)
    assert not (tmp_path / "out.json").exists()


def test_failed_write_keeps_the_old_file(tmp_path, monkeypatch):
    path = str(tmp_path / "state.json")
    save_state(path, new_state())
    before = (tmp_path / "state.json").read_text()
    st = new_state()
    st["repositories"]["o/r"] = {"bad": {1, 2}}  # a set cannot be serialized: the write fails part-way
    with pytest.raises(TypeError):
        save_state(path, st)
    assert (tmp_path / "state.json").read_text() == before
    assert os.listdir(tmp_path) == ["state.json"]


def test_recreated_repository_is_not_given_the_old_checkpoint():
    st = new_state()
    record_checkpoint(st, "o/r", 1, "2026-12-01T00:00:00Z")
    with pytest.raises(StateError, match="deleted and recreated"):
        record_checkpoint(st, "o/r", 2, "2026-12-02T00:00:00Z")


def test_repository_and_target_names_with_credential_words_are_allowed(tmp_path):
    """Regression: repository names such as huggingface/tokenizers were rejected as credentials."""
    path = str(tmp_path / "s.json")
    st = new_state()
    record_checkpoint(st, "huggingface/tokenizers", 1, "2026-12-01T00:00:00Z")
    st["mappings"]["secret-project-board"] = {"github:1:issue:2": {"target_id": "X-1", "hash": "h",
                                                                   "fields": {"token_count": 3}}}
    save_state(path, st)
    assert repo_checkpoint(load_state(path), "huggingface/tokenizers") == "2026-12-01T00:00:00Z"


@pytest.mark.parametrize("repositories,message", [
    ({"o/r": "oops"}, "must be an object"),
    ({"o/r": {"checkpoint": []}}, "checkpoint must be an object"),
    ({"o/r": {"checkpoint": {"issues_updated_since": 5}}}, "string or null"),
    ({"o/r": {"repository_id": "42"}}, "must be a number"),
])
def test_malformed_state_entries_are_rejected_cleanly(tmp_path, repositories, message):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"schema": "esyncbridge-state", "version": 1, "repositories": repositories}))
    with pytest.raises(StateError, match=message):
        load_state(str(p))


def test_malformed_mapping_records_are_rejected(tmp_path):
    p = tmp_path / "s.json"
    for mappings in ({"t": []}, {"t": {"k": "x"}}, {"t": {"k": {"api_key": "x"}}}):
        p.write_text(json.dumps({"schema": "esyncbridge-state", "version": 1, "mappings": mappings}))
        with pytest.raises(StateError):
            load_state(str(p))


def test_plan_rejects_newer_inventory_versions():
    inv = inventory([iss(1)])
    inv["version"] = 2
    with pytest.raises(MappingError, match="inventory version 2"):
        build_plan(inv, mapping(), new_state())
