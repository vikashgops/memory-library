"""Invalid input and injection-style boundaries."""

import pytest

from memorylib import MemoryLibError


def test_inverted_valid_window_rejected(lib):
    with pytest.raises(MemoryLibError, match="valid_to"):
        lib.assert_fact("A", "p", 1, valid_from="2026-03-10",
                        valid_to="2026-03-01")
    assert lib.current_facts() == []  # nothing half-written


def test_garbage_timestamp_rejected(lib):
    with pytest.raises(MemoryLibError, match="invalid timestamp"):
        lib.assert_fact("A", "p", 1, valid_from="not a date")
    with pytest.raises(MemoryLibError, match="invalid timestamp"):
        lib.assert_fact("A", "p", 1, valid_from="2026-03-01",
                        valid_to="yesterday-ish")


def test_correction_window_also_validated(lib):
    fact_id = lib.assert_fact("A", "p", 1, valid_from="2026-03-01")
    with pytest.raises(MemoryLibError):
        lib.correct_fact(fact_id, valid_to="2026-02-01")
    # original untouched
    assert lib.get_fact(fact_id)["superseded_at"] is None


def test_non_json_value_rejected(lib):
    with pytest.raises(MemoryLibError, match="JSON"):
        lib.assert_fact("A", "p", object(), "2026-03-01")


def test_hostile_strings_are_just_data(lib):
    hostile = "'; DROP TABLE facts; --"
    src = lib.add_source("hostile note", f"prefix {hostile} suffix")
    lib.assert_fact(hostile, hostile, {"x": hostile}, "2026-03-01",
                    source_id=src, excerpt=hostile)
    # stored verbatim, tables intact, queries still work
    assert lib.value_of(hostile, hostile)["value"] == {"x": hostile}
    assert lib._rows("SELECT COUNT(*) AS n FROM facts")[0]["n"] == 1
    assert "facts" in [r["name"] for r in lib._rows(
        "SELECT name FROM sqlite_master WHERE type='table'")]


def test_empty_and_unicode_inputs(lib):
    lib.assert_fact("राहुल", "शहर", "पुणे", "2026-03-01")
    assert lib.value_of("राहुल", "शहर")["value"] == "पुणे"


def test_time_travel_before_anything_is_empty_not_crash(lib):
    lib.assert_fact("A", "p", 1, "2026-03-01")
    assert lib.knowledge_at("1999-01-01T00:00:00") == []


def test_history_after_deletion_still_shows_we_once_knew(budget_lib, clock):
    """Deletion scrubs content, not history: the log still says what was
    believed when - just without the private text."""
    lib = budget_lib["lib"]
    clock.advance(hours=1)
    before_delete = clock.now()
    clock.advance(hours=1)
    lib.delete_source(budget_lib["source"])
    past = lib.knowledge_at(before_delete, entity="Team Alpha",
                            predicate="budget")
    assert [r["value"] for r in past] == [40]     # belief history preserved
    assert all(r["excerpt"] is None for r in past)  # content scrubbed
