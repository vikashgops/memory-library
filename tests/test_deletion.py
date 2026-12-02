"""Privacy deletion: content leaves every table and the event log itself."""


def test_deleted_source_content_is_scrubbed_everywhere(budget_lib):
    lib = budget_lib["lib"]
    lib.delete_source(budget_lib["source"])

    source = lib.get_source(budget_lib["source"])
    assert source["deleted"] == 1
    assert source["content"] is None
    assert source["title"] == "[deleted]"

    blob = str(lib.snapshot())
    assert "Budgets: Alpha 40" not in blob          # original content
    assert "Q1 budget sheet" not in blob            # its title
    assert "Alpha 40" not in blob                   # excerpts on facts
    for event in lib.events():
        assert "Alpha 40" not in str(event["payload"])


def test_facts_resting_on_deleted_source_are_retracted(budget_lib):
    lib = budget_lib["lib"]
    lib.delete_source(budget_lib["source"])
    assert lib.value_of("Team Alpha", "budget")["status"] == "unknown"
    assert lib.current_facts() == []


def test_dependent_conclusions_drop_when_source_is_deleted(budget_lib):
    lib = budget_lib["lib"]
    lib.delete_source(budget_lib["source"])
    total = lib.get_conclusion(budget_lib["total"]["id"])
    assert total["status"] == "invalid"
    assert total["value"] is None


def test_unrelated_evidence_survives_a_deletion(budget_lib, clock):
    lib = budget_lib["lib"]
    other = lib.add_source("Beta revision email", "Beta revised to 35")
    clock.advance(hours=1)
    lib.correct_fact(budget_lib["facts"]["Team Beta"], 35,
                     source_id=other, excerpt="Beta revised to 35")
    lib.delete_source(budget_lib["source"])

    beta = lib.get_fact(lib.value_of("Team Beta", "budget")["fact_id"])
    assert beta["excerpt"] == "Beta revised to 35"   # independent evidence kept
    assert lib.get_source(other)["content"] == "Beta revised to 35"


def test_replay_after_deletion_is_consistent_and_clean(budget_lib):
    lib = budget_lib["lib"]
    lib.delete_source(budget_lib["source"])
    clone = lib.replay()
    assert clone.snapshot() == lib.snapshot()
    assert "Alpha 40" not in str(clone.snapshot())


def test_deleting_a_missing_source_fails(lib):
    import pytest
    from memorylib import NotFound
    with pytest.raises(NotFound):
        lib.delete_source("src-does-not-exist")
