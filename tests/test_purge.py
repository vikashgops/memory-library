"""Privacy purge: irreversible removal - not retraction.

delete_source retracts (belief history kept). purge_source must remove the
source AND everything derived solely from it: fact values, predicates,
excerpts, dependent conclusions (transitively), orphaned entities - from
every table AND the event log, so replay cannot reconstruct any of it.

The tests use uniquely identifiable private values so any leak is visible.
"""

import json

import pytest

from memorylib import NotFound

SECRET_VALUE = 847293          # unique, searchable
SECRET_PRED = "salary-band-xq"
SECRET_CONTENT = "CONFIDENTIAL payroll: Rakesh band 847293"
SECRET_ENTITY = "Rakesh Personalfile"


@pytest.fixture
def private_lib(lib, clock):
    src = lib.add_source("Payroll letter", SECRET_CONTENT)
    lib.assert_fact(SECRET_ENTITY, SECRET_PRED, SECRET_VALUE, "2026-03-01",
                    source_id=src, excerpt="Rakesh band 847293")
    # an ordinary, independent fact that must survive any purge
    lib.assert_fact("Coffee machine", "floor", 3, "2026-03-01")
    return lib, src


def assert_secret_gone(lib, check_entity=True, check_pred=True):
    blob = str(lib.snapshot())
    markers = [str(SECRET_VALUE), SECRET_CONTENT,
               "Payroll letter", "Rakesh band 847293"]
    if check_pred:
        markers.append(SECRET_PRED)
    if check_entity:
        markers.append(SECRET_ENTITY)
    for marker in markers:
        assert marker not in blob, f"purge leaked: {marker}"


def test_purge_removes_every_trace(private_lib):
    lib, src = private_lib
    report = lib.purge_source(src)
    assert report["purged_facts"] == 1
    assert_secret_gone(lib)
    assert lib.value_of(SECRET_ENTITY, SECRET_PRED)["status"] == "unknown"
    # the independent fact is untouched
    assert lib.value_of("Coffee machine", "floor")["value"] == 3


def test_purge_is_not_time_travelable(private_lib, clock):
    lib, src = private_lib
    clock.advance(hours=1)
    before_purge = clock.now()
    clock.advance(hours=1)
    lib.purge_source(src)
    # even standing in the past, the fact is gone - that is what purge means
    assert lib.knowledge_at(before_purge, entity=SECRET_ENTITY,
                            predicate=SECRET_PRED) == []


def test_purge_removes_dependent_conclusions_transitively(private_lib):
    lib, src = private_lib
    direct = lib.derive("latest_value", {
        "entity": SECRET_ENTITY, "predicate": SECRET_PRED})
    assert direct["status"] == "valid"

    def double(view, params):
        return 2 * view.result_of(params["conclusion_id"])

    lib.register_rule("double_of", double)
    chained = lib.derive("double_of", {"conclusion_id": direct["id"]})
    assert chained["value"] == 2 * SECRET_VALUE

    report = lib.purge_source(src)
    assert report["purged_conclusions"] == 2
    assert lib.get_conclusion(direct["id"]) is None
    assert lib.get_conclusion(chained["id"]) is None
    assert_secret_gone(lib)  # 2x the secret must not survive in history either


def test_purge_drops_conflicts_and_branch_copies(private_lib):
    lib, src = private_lib
    lib.create_branch("experiment")     # branch copies carry the secret
    other = lib.assert_fact(SECRET_ENTITY, SECRET_PRED, 111111, "2026-03-01",
                            source_id=lib.add_source("Public posting", "band 111111"))
    assert len(lib.conflicts(open_only=True)) == 1

    lib.purge_source(src)
    # The entity and predicate survive legitimately: the independent public
    # fact still references them. Only source-derived secrets must be gone.
    assert_secret_gone(lib, check_entity=False, check_pred=False)
    # the independent 111111 survives; with only one side left, no conflict
    assert lib.conflicts(open_only=True) == []
    assert lib.value_of(SECRET_ENTITY, SECRET_PRED)["value"] == 111111
    assert lib.current_facts("experiment") != []  # branch itself survives


def test_purge_leaves_an_audit_marker_without_content(private_lib):
    lib, src = private_lib
    lib.purge_source(src)
    markers = lib.events("source.purged")
    assert len(markers) == 1
    assert str(markers[0]["payload"]) == f"{{'source_id': '{src}'}}"


def test_replay_after_purge_reaches_identical_state(private_lib, clock):
    lib, src = private_lib
    lib.create_branch("experiment")
    lib.derive("latest_value", {"entity": SECRET_ENTITY, "predicate": SECRET_PRED})
    clock.advance(hours=1)
    lib.purge_source(src)
    assert lib.replay().snapshot() == lib.snapshot()
    assert_secret_gone(lib.replay())


def test_purge_after_retraction_still_purges(private_lib):
    lib, src = private_lib
    lib.delete_source(src)              # retracted first...
    lib.purge_source(src)               # ...then purged: rows must go
    assert_secret_gone(lib)
    assert lib.current_facts() == [] or all(
        f["source_id"] != src for f in lib.current_facts())


def test_purge_missing_source_fails(lib):
    with pytest.raises(NotFound):
        lib.purge_source("src-nope")


def test_retraction_keeps_belief_history_but_purge_does_not(private_lib, clock):
    """The two operations side by side: retract first on a second source."""
    lib, src = private_lib
    other = lib.add_source("Other doc", "Rakesh band 847293")
    lib.assert_fact(SECRET_ENTITY, "other-pred", "other-val", "2026-03-01",
                    source_id=other, excerpt="Rakesh band 847293")
    clock.advance(hours=1)
    before = clock.now()
    clock.advance(hours=1)
    lib.delete_source(other)            # retraction: content gone, history kept
    past = lib.knowledge_at(before, entity=SECRET_ENTITY, predicate="other-pred")
    assert [r["value"] for r in past] == ["other-val"]

    lib.purge_source(src)               # purge: no history at all
    assert lib.knowledge_at(before, entity=SECRET_ENTITY,
                            predicate=SECRET_PRED) == []
