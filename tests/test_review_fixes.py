"""Regression tests for the independent review findings (v4 -> v5).

Each test pins one finding with a hard assertion; the scenarios mirror the
reviewer's probe file.
"""

import json

import pytest
from fastapi.testclient import TestClient

from memorylib import MemoryLibError, MemoryLibrary, NotFound


# -- 1. nested merges: out-of-order split is rejected atomically -------------

def test_out_of_order_split_is_rejected_with_guidance(lib):
    lib.assert_fact("A", "city", "Pune", "2026-03-01")
    lib.assert_fact("B", "team", "X", "2026-03-01")
    lib.assert_fact("C", "dept", "Y", "2026-03-01")
    lib.merge_entities("B", "A")
    lib.merge_entities("C", "B")
    with pytest.raises(MemoryLibError, match="outer merge first"):
        lib.split_entity("B", "A")          # B is itself inside C
    # nothing moved: A's facts still sit on the survivor
    assert lib.value_of("C", "city")["value"] == "Pune"


def test_reverse_order_splits_restore_each_entity(lib):
    lib.assert_fact("A", "city", "Pune", "2026-03-01")
    lib.assert_fact("B", "team", "X", "2026-03-01")
    lib.add_entity("C")
    lib.merge_entities("B", "A")
    lib.merge_entities("C", "B")
    lib.split_entity("C", "B")              # outer first
    lib.split_entity("B", "A")              # then inner
    assert lib.value_of("A", "city")["value"] == "Pune"
    assert lib.value_of("B", "team")["value"] == "X"
    assert lib.value_of("B", "city")["status"] == "unknown"


# -- 2. provenance-aware scrubbing: identical content elsewhere survives -----

def test_duplicate_content_source_survives_deletion_and_replay(lib):
    s1 = lib.add_source("Sheet one", "identical private content 12345")
    s2 = lib.add_source("Sheet two", "identical private content 12345")
    fid = lib.assert_fact("A", "p", 1, "2026-03-01", source_id=s2,
                          excerpt="identical private content 12345")
    lib.delete_source(s1)
    assert lib.get_source(s2)["content"] == "identical private content 12345"
    # the fact's own source still contains the quote, so it is kept
    assert lib.get_fact(fid)["excerpt"] == "identical private content 12345"
    clone = lib.replay()
    assert clone.snapshot() == lib.snapshot()


def test_purge_with_duplicate_content_keeps_independent_source(lib):
    s1 = lib.add_source("Sheet one", "shared text 555000111")
    lib.assert_fact("A", "p", 5, "2026-03-01", source_id=s1,
                    excerpt="shared text 555000111")
    s2 = lib.add_source("Sheet two", "shared text 555000111")
    keep = lib.assert_fact("A", "q", 7, "2026-03-01", source_id=s2,
                           excerpt="shared text 555000111")
    lib.purge_source(s1)
    assert lib.get_source(s2)["content"] == "shared text 555000111"
    assert lib.get_fact(keep)["excerpt"] == "shared text 555000111"
    assert lib.replay().snapshot() == lib.snapshot()


# -- 3. unlinked and cross-source quotes of a deleted document ---------------

def test_excerpt_without_source_is_rejected_at_the_door(lib):
    lib.add_source("HR memo", "salary of Rohan is 900000")
    with pytest.raises(MemoryLibError, match="unverifiable quote"):
        lib.assert_fact("Rohan", "salary", 900000, "2026-03-01",
                        excerpt="salary of Rohan is 900000")


def _legacy_cross_quote(lib, sheet_b):
    """A fact that quotes another source's document - impossible through the
    validating front door, but present in legacy/merged data. Built directly
    so the deletion scrub can be tested against it."""
    entity_id = lib.add_entity("X")
    fact_id = "f-legacy-quote"
    lib.conn.execute(
        "INSERT INTO facts(id, branch, entity_id, predicate, value, valid_from,"
        " valid_to, source_id, excerpt, branched_from, status, recorded_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,'active',?)",
        (fact_id, "main", entity_id, "p", "1", "2026-03-01", None,
         sheet_b, "salary of Rohan is 900000", None, "2026-03-01T00:00:00"))
    lib.conn.execute(
        "INSERT INTO events(type, branch, recorded_at, payload)"
        " VALUES ('fact.asserted','main',?,?)",
        ("2026-03-01T00:00:00", json.dumps({
            "fact_id": fact_id, "entity_id": entity_id, "predicate": "p",
            "value": 1, "valid_from": "2026-03-01", "valid_to": None,
            "source_id": sheet_b,
            "excerpt": "salary of Rohan is 900000", "branched_from": None})))
    lib.conn.commit()
    return fact_id


def test_cross_source_quote_of_deleted_document_is_scrubbed(lib):
    secret = lib.add_source("HR memo", "salary of Rohan is 900000")
    sheet_b = lib.add_source("Sheet B", "public sheet")
    fid = _legacy_cross_quote(lib, sheet_b)
    lib.delete_source(secret)
    fact = lib.get_fact(fid)
    assert fact["excerpt"] is None          # the quote dies with the document
    assert fact["value"] == "1"             # the fact itself keeps its value
    assert fact["source_id"] == sheet_b     # ... and its declared provenance
    # and the quote is gone from the event log too (replay-safe)
    blob = json.dumps([e["payload"] for e in lib.events()])
    assert "salary of Rohan" not in blob
    assert lib.replay().snapshot() == lib.snapshot()


def test_cross_source_quote_scrubbed_on_purge(lib):
    secret = lib.add_source("HR memo", "salary of Rohan is 900000")
    sheet_b = lib.add_source("Sheet B", "public sheet")
    fid = _legacy_cross_quote(lib, sheet_b)
    lib.purge_source(secret)
    assert lib.get_fact(fid)["excerpt"] is None
    assert lib.replay().snapshot() == lib.snapshot()


# -- 4. disjoint valid windows are a timeline, not a conflict -----------------

def test_disjoint_valid_windows_do_not_conflict(lib):
    lib.assert_fact("Server", "status", "maintenance",
                    valid_from="2026-03-10", valid_to="2026-03-12")
    lib.assert_fact("Server", "status", "up",
                    valid_from="2026-03-12", valid_to="2026-03-20")
    assert lib.conflicts(open_only=True) == []
    result = lib.value_of("Server", "status")
    assert result["status"] == "value"
    assert result["value"] == "up"          # latest-starting window answers


def test_overlapping_windows_still_conflict(lib):
    lib.assert_fact("Server", "status", "maintenance",
                    valid_from="2026-03-10", valid_to="2026-03-13")
    lib.assert_fact("Server", "status", "up",
                    valid_from="2026-03-12", valid_to="2026-03-20")
    assert len(lib.conflicts(open_only=True)) == 1
    assert lib.value_of("Server", "status")["status"] == "conflict"


def test_rules_see_disjoint_windows_as_latest_not_conflict(lib):
    lib.assert_fact("Server", "status", "maintenance",
                    valid_from="2026-03-10", valid_to="2026-03-12")
    lib.assert_fact("Server", "status", "up",
                    valid_from="2026-03-12", valid_to="2026-03-20")
    concl = lib.derive("latest_value",
                       {"entity": "Server", "predicate": "status"})
    assert concl["status"] == "valid"
    assert concl["value"] == "up"


# -- 5. re-merging an unresolved branch is idempotent -------------------------

def test_double_merge_does_not_duplicate(lib):
    lib.assert_fact("G", "budget", 25, "2026-03-01")
    lib.create_branch("exp")
    fact_id = lib.value_of("G", "budget", branch="exp")["fact_id"]
    lib.correct_fact(fact_id, 32)
    lib.merge_branch("exp")
    second = lib.merge_branch("exp")
    entity_id = lib.resolve_entity("G")
    rows = lib.current_facts("main", entity_id=entity_id, predicate="budget")
    assert sorted(r["value"] for r in rows) == ["25", "32"]
    assert second["added"] == [] and second["conflicts"] == []
    assert second["skipped"] != []
    assert len(lib.conflicts(open_only=True)) == 1


# -- 6. evidence verification at assert and correction time -------------------

def test_fabricated_excerpt_is_rejected(lib):
    src = lib.add_source("Real sheet", "Alpha budget 40")
    with pytest.raises(MemoryLibError, match="verbatim span"):
        lib.assert_fact("Alpha", "budget", 40, "2026-03-01", source_id=src,
                        excerpt="TEXT THAT NEVER APPEARS IN THE SOURCE")


def test_unknown_or_deleted_source_is_rejected(lib):
    with pytest.raises(NotFound):
        lib.assert_fact("A", "p", 1, "2026-03-01", source_id="src-nope")
    src = lib.add_source("doc", "some content here")
    lib.delete_source(src)
    with pytest.raises(MemoryLibError, match="deleted"):
        lib.assert_fact("A", "p", 1, "2026-03-01", source_id=src,
                        excerpt="some content")


def test_correction_with_new_evidence_is_verified(lib):
    src = lib.add_source("Real sheet", "Alpha budget 40")
    fid = lib.assert_fact("Alpha", "budget", 40, "2026-03-01", source_id=src,
                          excerpt="Alpha budget 40")
    with pytest.raises(MemoryLibError, match="unverifiable quote"):
        lib.correct_fact(fid, 41, excerpt="no source to check me")
    src2 = lib.add_source("Revised sheet", "Alpha budget 41")
    new_id = lib.correct_fact(fid, 41, source_id=src2, excerpt="Alpha budget 41")
    assert lib.get_fact(new_id)["excerpt"] == "Alpha budget 41"


# -- 7. API: unknown entity means empty, never an unfiltered list ------------

def test_api_facts_unknown_entity_returns_empty(api):
    api.post("/facts", json={"entity": "Gamma", "predicate": "budget",
                             "value": 25, "valid_from": "2026-03-01"})
    assert api.get("/facts", params={"entity": "NoSuchEntity"}).json() == []
    assert len(api.get("/facts").json()) == 1   # unfiltered still works


# -- 8. minors: explicit null correction, actor attribution -------------------

def test_correct_fact_can_set_value_to_null(lib):
    fid = lib.assert_fact("A", "note", "something", "2026-03-01")
    new_id = lib.correct_fact(fid, value=None)
    assert lib.value_of("A", "note")["value"] is None
    assert lib.get_fact(new_id)["id"] != fid


def test_api_correction_honors_explicit_null(api):
    fact_id = api.post("/facts", json={
        "entity": "A", "predicate": "note", "value": "something",
        "valid_from": "2026-03-01"}).json()["id"]
    res = api.post(f"/facts/{fact_id}/correct", json={"value": None})
    assert res.status_code == 200
    assert api.get("/value", params={"entity": "A",
                                     "predicate": "note"}).json()["value"] is None


def test_actor_is_attributed_on_events(lib):
    src = lib.add_source("doc", "Alpha budget 40", actor="alice")
    lib.assert_fact("Alpha", "budget", 40, "2026-03-01", source_id=src,
                    excerpt="Alpha budget 40", actor="alice")
    by_type = {e["type"]: e["actor"] for e in lib.events()}
    assert by_type["source.added"] == "alice"
    assert by_type["fact.asserted"] == "alice"
    assert by_type["entity.added"] == "system"  # implicit, no caller to name


@pytest.fixture
def api(tmp_path, monkeypatch):
    import importlib
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "t.db"))
    import api.main as api_main
    importlib.reload(api_main)
    return TestClient(api_main.app)
