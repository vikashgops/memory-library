"""Hardening: transaction atomicity, physical remnants after purge,
interval-window queries, and proof/history validity after deletion."""

import json

import pytest

from memorylib import MemoryLibrary, NotFound


# -- transaction atomicity ---------------------------------------------------

def test_failed_purge_rolls_back_completely(lib, monkeypatch):
    src = lib.add_source("Payroll", "CONFIDENTIAL: band 847293")
    fid = lib.assert_fact("Rakesh", "band", 847293, "2026-03-01",
                          source_id=src, excerpt="band 847293")
    monkeypatch.setattr(lib, "_rewrite_log_for_purge",
                        lambda *a, **k: (_ for _ in ()).throw(
                            RuntimeError("crash mid-purge")))
    with pytest.raises(RuntimeError):
        lib.purge_source(src)
    # nothing happened: source live, fact live, no marker event
    assert lib.get_source(src)["content"] == "CONFIDENTIAL: band 847293"
    assert lib.get_fact(fid)["status"] == "active"
    assert lib.events("source.purged") == []
    assert lib.replay().snapshot() == lib.snapshot()


def test_failed_cascade_rolls_back_the_triggering_event(lib):
    def boom(view, params):
        raise RuntimeError("rule exploded")

    lib.register_rule("boom", boom)
    lib.assert_fact("A", "p", 1, "2026-03-01")
    with pytest.raises(RuntimeError):
        lib.derive("boom", {})
    # the failed derive left no conclusion row and no events at all
    assert lib.conclusions() == []
    assert lib.events("conclusion.derived") == []
    assert lib.replay().snapshot() == lib.snapshot()


def test_failed_correction_leaves_original_fact_untouched(lib):
    fid = lib.assert_fact("A", "p", 1, "2026-03-01")
    with pytest.raises(Exception):
        lib.correct_fact(fid, 2, excerpt="quote with no source")
    assert lib.value_of("A", "p")["value"] == 1
    assert lib.get_fact(fid)["superseded_at"] is None
    assert lib.events("fact.corrected") == []


# -- physical remnants in the database file ----------------------------------

def test_purged_bytes_leave_the_database_file(tmp_path):
    path = str(tmp_path / "t.db")
    lib = MemoryLibrary(path)
    marker = "ULTRA-SECRET-99001122"
    src = lib.add_source("vault", f"memo body {marker}")
    lib.assert_fact("E", "p", marker, "2026-03-01", source_id=src,
                    excerpt=f"memo body {marker}")
    lib.purge_source(src)
    raw = open(path, "rb").read()
    assert marker.encode() not in raw
    del lib
    reopened = MemoryLibrary(path)          # a fresh process sees the same
    assert marker not in str(reopened.snapshot())
    assert marker.encode() not in open(path, "rb").read()


def test_retracted_bytes_leave_the_database_file(tmp_path):
    path = str(tmp_path / "t.db")
    lib = MemoryLibrary(path)
    marker = "RETRACT-ME-33445566"
    src = lib.add_source("doc", f"content {marker}")
    lib.assert_fact("E", "p", "v", "2026-03-01", source_id=src,
                    excerpt=f"content {marker}")
    lib.delete_source(src)
    assert marker.encode() not in open(path, "rb").read()
    # but belief history still answers - retraction is not a purge
    assert lib.fact_history("E", "p")[0]["value"] == "v"


# -- interval-window queries ---------------------------------------------------

@pytest.fixture
def windowed(lib):
    lib.assert_fact("Server", "status", "maintenance",
                    valid_from="2026-03-10", valid_to="2026-03-13")
    lib.assert_fact("Server", "status", "up",
                    valid_from="2026-03-12", valid_to="2026-03-20")
    return lib


def test_window_covering_the_overlap_sees_the_conflict(windowed):
    result = windowed.value_of("Server", "status",
                               window_from="2026-03-12", window_to="2026-03-13")
    assert result["status"] == "conflict"
    assert {c["value"] for c in result["candidates"]} == {"maintenance", "up"}


def test_window_outside_the_overlap_gets_one_answer(windowed):
    result = windowed.value_of("Server", "status",
                               window_from="2026-03-15", window_to="2026-03-18")
    assert result["status"] == "value"
    assert result["value"] == "up"


def test_window_before_everything_is_unknown(windowed):
    result = windowed.value_of("Server", "status",
                               window_from="2026-03-01", window_to="2026-03-05")
    assert result["status"] == "unknown"


def test_current_facts_window_filter(windowed):
    rows = windowed.current_facts(window_from="2026-03-19",
                                  window_to="2026-03-25")
    assert [json.loads(r["value"]) for r in rows] == ["up"]


# -- proof and history validity after deletion ---------------------------------

def test_proof_fact_after_retraction_marks_source_deleted(lib):
    src = lib.add_source("Budget sheet", "Alpha 40 approved")
    fid = lib.assert_fact("Alpha", "budget", 40, "2026-03-01",
                          source_id=src, excerpt="Alpha 40")
    lib.delete_source(src)
    proof = lib.proof_fact(fid)
    assert proof["source"]["deleted"] is True
    assert proof["source"]["title"] == "[deleted]"
    assert proof["source"]["excerpt"] is None
    assert proof["events"]  # the trail itself survives - belief history kept


def test_render_proof_after_retraction_shows_why_invalid(lib):
    src = lib.add_source("Budget sheet", "Alpha 40 approved")
    lib.assert_fact("Alpha", "budget", 40, "2026-03-01",
                    source_id=src, excerpt="Alpha 40")
    concl = lib.derive("latest_value", {"entity": "Alpha", "predicate": "budget"})
    lib.delete_source(src)
    text = lib.render_proof(concl["id"])
    assert "invalid" in text
    assert "Alpha 40" not in text  # proof never quotes retracted text


def test_purged_conclusion_and_fact_are_gone_from_history(lib):
    src = lib.add_source("Payroll", "band 847293")
    fid = lib.assert_fact("Rakesh", "band", 847293, "2026-03-01",
                          source_id=src, excerpt="band 847293")
    concl = lib.derive("latest_value", {"entity": "Rakesh", "predicate": "band"})
    lib.purge_source(src)
    with pytest.raises(NotFound):
        lib.proof_fact(fid)
    # no events remain for either, so both histories are simply empty
    assert lib.conclusion_history(concl["id"]) == []
    assert lib.fact_history("Rakesh", "band") == []
    assert lib.conflicts() == []
    for event in lib.events():           # every payload still parses
        assert isinstance(event["payload"], dict)


def test_proof_after_correction_cites_the_new_source(lib):
    old = lib.add_source("Old sheet", "Alpha 40 approved")
    fid = lib.assert_fact("Alpha", "budget", 40, "2026-03-01",
                          source_id=old, excerpt="Alpha 40")
    new = lib.add_source("Revised sheet", "Alpha 41 approved")
    new_id = lib.correct_fact(fid, 41, source_id=new, excerpt="Alpha 41")
    proof = lib.proof_fact(new_id)
    assert proof["source"]["title"] == "Revised sheet"
    assert proof["source"]["excerpt"] == "Alpha 41"


# -- purge lineage: historical events of surviving conclusions --------------

def test_surviving_conclusion_loses_tainted_history(lib, clock):
    a = lib.add_source("Old memo", "salary of Rohan is 900000")
    b = lib.add_source("New memo", "salary of Rohan is 950000")
    fid = lib.assert_fact("Rohan", "salary", 900000, "2026-03-01",
                          source_id=a, excerpt="salary of Rohan is 900000")
    concl = lib.derive("latest_value", {"entity": "Rohan", "predicate": "salary"})
    clock.advance(hours=1)
    lib.correct_fact(fid, 950000, source_id=b,
                     excerpt="salary of Rohan is 950000")
    clock.advance(hours=1)
    lib.purge_source(a)
    # the conclusion survives on independent lineage, but its tainted
    # historical states are gone - the purged value appears nowhere
    assert lib.value_of("Rohan", "salary")["value"] == 950000
    assert "900000" not in str(lib.snapshot())
    history = lib.conclusion_history(concl["id"])
    assert [h["value"] for h in history] == [950000]
    assert lib.replay().snapshot() == lib.snapshot()


def test_conclusion_about_purged_entity_is_removed(lib):
    src = lib.add_source("HR memo", "salary of Rohan is 900000")
    lib.assert_fact("Rohan", "salary", 900000, "2026-03-01",
                    source_id=src, excerpt="salary of Rohan is 900000")
    # an invalid conclusion that still NAMES the purged subject in params
    stalled = lib.derive("latest_value",
                         {"entity": "Rohan", "predicate": "department"})
    assert stalled["status"] == "invalid"
    report = lib.purge_source(src)
    assert report["purged_conclusions"] == 1
    assert lib.get_conclusion(stalled["id"]) is None
    assert "Rohan" not in str(lib.snapshot())
    assert lib.replay().snapshot() == lib.snapshot()


def test_entity_name_substrings_are_not_touched(lib):
    s1 = lib.add_source("Memo", "A score: 5")
    lib.assert_fact("A", "score", 5, "2026-03-01", source_id=s1,
                    excerpt="A score: 5")
    s2 = lib.add_source("Sheet", "Team Alpha budget: 40")
    fid = lib.assert_fact("Team Alpha", "budget", 40, "2026-03-01",
                          source_id=s2, excerpt="Team Alpha budget: 40")
    concl = lib.derive("latest_value",
                       {"entity": "Team Alpha", "predicate": "budget"})
    lib.purge_source(s1)
    # nothing about Team Alpha is mangled, live or replayed
    assert lib.value_of("Team Alpha", "budget")["value"] == 40
    assert lib.get_source(s2)["content"] == "Team Alpha budget: 40"
    assert "[purged]" not in str(lib.snapshot())
    clone = lib.replay()
    assert clone.snapshot() == lib.snapshot()
    assert clone.value_of("Team Alpha", "budget")["value"] == 40
    # and the surviving conclusion still recomputes
    lib.correct_fact(fid, 41, source_id=s2, excerpt="Team Alpha budget: 40")
    assert lib.get_conclusion(concl["id"])["value"] == 41


def test_unrelated_text_mentioning_purged_name_survives(lib):
    secret = lib.add_source("HR memo", "Rohan salary 900000")
    lib.assert_fact("Rohan", "salary", 900000, "2026-03-01",
                    source_id=secret, excerpt="Rohan salary 900000")
    note_src = lib.add_source("Tech notes", "Rohan recommends Postgres")
    lib.assert_fact("Infra", "note", "Rohan recommends Postgres",
                    "2026-03-01", source_id=note_src,
                    excerpt="Rohan recommends Postgres")
    lib.purge_source(secret)
    assert lib.value_of("Infra", "note")["value"] == "Rohan recommends Postgres"
    assert lib.get_source(note_src)["content"] == "Rohan recommends Postgres"
    assert lib.replay().snapshot() == lib.snapshot()


# -- surgical conflict resolution ---------------------------------------------

def test_resolution_retracts_only_actual_competitors(lib):
    keep_id = lib.assert_fact("Server", "status", "up",
                              valid_from="2026-03-12", valid_to="2026-03-20")
    lib.assert_fact("Server", "status", "maintenance",
                    valid_from="2026-03-10", valid_to="2026-03-12")
    rival_id = lib.assert_fact("Server", "status", "degraded",
                               valid_from="2026-03-11", valid_to="2026-03-13")
    conflict = lib.conflicts(open_only=True)[0]
    lib.resolve_conflict(conflict["id"], keep_id)
    # the overlapping rival is retracted...
    assert lib.get_fact(rival_id)["status"] == "retracted"
    # ...but the disjoint maintenance window was innocent and survives
    maintenance = [f for f in lib.current_facts(
        entity_id=lib.resolve_entity("Server"), predicate="status")
        if json.loads(f["value"]) == "maintenance"]
    assert len(maintenance) == 1
    assert lib.conflicts(open_only=True) == []
    result = lib.value_of("Server", "status",
                          window_from="2026-03-10", window_to="2026-03-11")
    assert result["value"] == "maintenance"


# -- purge of merged-away entities ---------------------------------------------

def test_purge_removes_merged_away_entity(lib):
    src = lib.add_source("HR memo", "salary of Rohan is 900000")
    lib.assert_fact("Rohan", "salary", 900000, "2026-03-01",
                    source_id=src, excerpt="salary of Rohan is 900000")
    lib.add_entity("R. Sharma")
    lib.merge_entities("R. Sharma", "Rohan")     # alias: Rohan merged away
    lib.purge_source(src)
    blob = str(lib.snapshot())
    assert "Rohan" not in blob
    assert "Sharma" not in blob                  # survivor had only this tie
    assert lib.entities() == []
    assert lib.replay().snapshot() == lib.snapshot()


def test_independently_supported_alias_survives_purge(lib):
    secret = lib.add_source("HR memo", "salary of Rohan is 900000")
    lib.assert_fact("Rohan", "salary", 900000, "2026-03-01",
                    source_id=secret, excerpt="salary of Rohan is 900000")
    public = lib.add_source("Org chart", "Rohan leads platform")
    lib.assert_fact("Rohan", "role", "platform lead", "2026-03-01",
                    source_id=public, excerpt="Rohan leads platform")
    lib.add_entity("R. Sharma")
    lib.merge_entities("R. Sharma", "Rohan")
    lib.purge_source(secret)
    # the role fact had an independent source, so the alias is real history
    assert lib.value_of("R. Sharma", "role")["value"] == "platform lead"
    names = [e["name"] for e in lib.entities()]
    assert "Rohan" in names and "R. Sharma" in names
    assert "900000" not in str(lib.snapshot())
    assert lib.replay().snapshot() == lib.snapshot()
    # and the merge can still be undone
    lib.split_entity("R. Sharma", "Rohan")
    assert lib.value_of("Rohan", "role")["value"] == "platform lead"


def test_empty_alias_is_not_swept_by_unrelated_purge(lib):
    lib.add_entity("Rohan")
    lib.add_entity("R. Sharma")
    lib.merge_entities("R. Sharma", "Rohan")     # alias moved no facts
    src = lib.add_source("Other", "unrelated content 11223")
    lib.assert_fact("Infra", "cost", 5, "2026-03-01", source_id=src,
                    excerpt="unrelated content 11223")
    lib.purge_source(src)
    names = [e["name"] for e in lib.entities()]
    assert "Rohan" in names and "R. Sharma" in names
    assert lib.replay().snapshot() == lib.snapshot()
