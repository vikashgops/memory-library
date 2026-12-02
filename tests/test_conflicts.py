"""Disagreeing sources: conflicts are returned, never decided."""


def test_disagreement_returns_conflict_with_both_candidates(lib):
    s1 = lib.add_source("Sheet A", "Gamma budget: 25")
    s2 = lib.add_source("Sheet B", "Gamma budget: 32")
    lib.assert_fact("Team Gamma", "budget", 25, "2026-03-01",
                    source_id=s1, excerpt="25")
    lib.assert_fact("Team Gamma", "budget", 32, "2026-03-01",
                    source_id=s2, excerpt="32")

    answer = lib.value_of("Team Gamma", "budget")
    assert answer["status"] == "conflict"
    assert sorted(c["value"] for c in answer["candidates"]) == [25, 32]
    # both candidates name their source - the system refuses to pick
    assert all(c["source"] for c in answer["candidates"])


def test_open_conflict_record_tracks_the_disagreeing_facts(lib):
    a = lib.assert_fact("Team Gamma", "budget", 25, "2026-03-01")
    b = lib.assert_fact("Team Gamma", "budget", 32, "2026-03-01")
    open_conflicts = lib.conflicts(open_only=True)
    assert len(open_conflicts) == 1
    assert sorted(open_conflicts[0]["fact_ids"]) == sorted([a, b])


def test_agreeing_duplicates_are_not_a_conflict(lib):
    lib.assert_fact("Team Gamma", "budget", 25, "2026-03-01")
    lib.assert_fact("Team Gamma", "budget", 25, "2026-03-01")
    assert lib.value_of("Team Gamma", "budget")["status"] == "value"
    assert lib.conflicts(open_only=True) == []


def test_conflict_auto_resolves_when_facts_agree_again(lib, clock):
    lib.assert_fact("Team Gamma", "budget", 25, "2026-03-01")
    other = lib.assert_fact("Team Gamma", "budget", 32, "2026-03-01")
    assert len(lib.conflicts(open_only=True)) == 1
    clock.advance(hours=1)
    lib.correct_fact(other, 25)
    assert lib.conflicts(open_only=True) == []
    assert lib.conflicts()[0]["resolution"] == "auto"
    assert lib.value_of("Team Gamma", "budget")["value"] == 25


def test_manual_resolution_retracts_the_loser(lib):
    a = lib.assert_fact("Team Gamma", "budget", 25, "2026-03-01")
    lib.assert_fact("Team Gamma", "budget", 32, "2026-03-01")
    conflict = lib.conflicts(open_only=True)[0]
    lib.resolve_conflict(conflict["id"], keep_fact_id=a)
    assert lib.value_of("Team Gamma", "budget")["value"] == 25
    assert lib.conflicts()[0]["status"] == "resolved"
    assert lib.conflicts()[0]["resolution"] == "manual"


def test_distinct_predicates_do_not_conflict(lib):
    lib.assert_fact("Team Gamma", "budget", 25, "2026-03-01")
    lib.assert_fact("Team Gamma", "headcount", 12, "2026-03-01")
    assert lib.conflicts(open_only=True) == []
