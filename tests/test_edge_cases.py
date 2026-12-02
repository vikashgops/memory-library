"""Edge cases and guard rails."""

import pytest

from memorylib import BranchExists, MemoryLibError, NotFound


def test_metadata_only_correction_keeps_evidence(lib):
    fact_id = lib.assert_fact("Server", "status", "maintenance",
                              "2026-03-10", valid_to="2026-03-12",
                              source_id=lib.add_source("ops mail", "window 10-12"),
                              excerpt="window 10-12")
    new_id = lib.correct_fact(fact_id, valid_to="2026-03-13")  # value unchanged
    new = lib.get_fact(new_id)
    assert new["excerpt"] == "window 10-12"      # evidence carried over
    assert new["source_id"] is not None
    assert new["valid_to"].startswith("2026-03-13")


def test_value_correction_without_new_evidence_drops_stale_excerpt(lib):
    src = lib.add_source("deploy log", 'line 41: said "up" at noon')
    fact_id = lib.assert_fact("Server", "status", "up", "2026-03-10",
                              source_id=src, excerpt='said "up"')
    new_id = lib.correct_fact(fact_id, "down")
    # the old quote describes the old value; keeping it would falsify proofs
    assert lib.get_fact(new_id)["excerpt"] is None


def test_correcting_a_superseded_fact_fails(lib):
    fact_id = lib.assert_fact("A", "p", 1, "2026-03-01")
    lib.correct_fact(fact_id, 2)
    with pytest.raises(NotFound):
        lib.correct_fact(fact_id, 3)


def test_value_of_unknown_entity_is_unknown_not_crash(lib):
    assert lib.value_of("Nobody", "budget")["status"] == "unknown"


def test_knowledge_at_combines_both_clocks(lib, clock):
    lib.assert_fact("A", "p", 1, valid_from="2026-02-01", valid_to="2026-03-10")
    clock.advance(days=1)
    lib.assert_fact("A", "p", 2, valid_from="2026-03-10")
    # at the very start we knew the first fact; ask it about March 1st
    rows = lib.knowledge_at("2026-03-01T10:00:00", valid_at="2026-03-01",
                            entity="A", predicate="p")
    assert [r["value"] for r in rows] == [1]
    # the same recorded moment knows nothing about March 15th
    assert lib.knowledge_at("2026-03-01T10:00:00", valid_at="2026-03-15",
                            entity="A", predicate="p") == []


def test_three_way_disagreement_is_one_conflict(lib):
    for value in (25, 28, 32):
        lib.assert_fact("Gamma", "budget", value, "2026-03-01")
    open_conflicts = lib.conflicts(open_only=True)
    assert len(open_conflicts) == 1
    assert len(open_conflicts[0]["fact_ids"]) == 3
    answer = lib.value_of("Gamma", "budget")
    assert sorted(c["value"] for c in answer["candidates"]) == [25, 28, 32]


def test_entity_merge_can_create_a_conflict_and_split_clears_it(lib):
    lib.assert_fact("Rahul A", "city", "Pune", "2026-03-01")
    lib.assert_fact("Rahul B", "city", "Goa", "2026-03-01")
    lib.merge_entities("Rahul A", "Rahul B")
    assert len(lib.conflicts(open_only=True)) == 1   # one person, two cities
    lib.split_entity("Rahul A", "Rahul B")
    assert lib.conflicts(open_only=True) == []       # people apart, no conflict


def test_merging_a_branch_into_itself_is_a_noop(budget_lib):
    lib = budget_lib["lib"]
    report = lib.merge_branch("main", "main")
    assert report == {"added": [], "skipped": [], "conflicts": []}


def test_deriving_an_unknown_rule_fails(lib):
    with pytest.raises(NotFound):
        lib.derive("no_such_rule", {})


def test_deleting_twice_fails(budget_lib):
    lib = budget_lib["lib"]
    lib.delete_source(budget_lib["source"])
    with pytest.raises(NotFound):
        lib.delete_source(budget_lib["source"])


def test_resolving_with_an_outsider_fact_fails(lib):
    a = lib.assert_fact("Gamma", "budget", 25, "2026-03-01")
    lib.assert_fact("Gamma", "budget", 32, "2026-03-01")
    outsider = lib.assert_fact("Delta", "budget", 1, "2026-03-01")
    conflict = lib.conflicts(open_only=True)[0]
    with pytest.raises(MemoryLibError):
        lib.resolve_conflict(conflict["id"], outsider)


def test_builtin_aggregate_rules(lib):
    for name, amount in [("A", 10), ("B", 20), ("C", 30)]:
        lib.assert_fact(name, "score", amount, "2026-03-01")
    params = {"entities": ["A", "B", "C"], "predicate": "score"}
    assert lib.derive("avg_values", params)["value"] == 20
    assert lib.derive("min_value", params)["value"] == 10
    assert lib.derive("max_value", params)["value"] == 30


def test_persistence_roundtrip_file_backed(tmp_path):
    from memorylib import MemoryLibrary
    path = str(tmp_path / "m.db")
    lib = MemoryLibrary(path)
    lib.assert_fact("A", "p", 1, "2026-03-01")
    reopened = MemoryLibrary(path)
    assert reopened.value_of("A", "p")["value"] == 1
