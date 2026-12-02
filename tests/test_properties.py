"""Property-based invariants over random operation sequences.

Hypothesis generates arbitrary mixes of assertions, corrections, retractions
and derivations; whatever happens, the rules of the engine must hold.
"""

import json

from hypothesis import HealthCheck, given, settings, strategies as st

from memorylib import ManualClock, MemoryLibrary, MemoryLibError, NotFound

ENTITIES = ["A", "B", "C"]
PREDICATES = ["p", "q"]


def random_op(draw, lib, ids):
    """One random operation; legitimate failures (split without merge, etc.)
    are fine - the invariants must hold regardless."""
    kind = draw(st.sampled_from(
        ["assert", "assert", "correct", "retract", "derive",
         "branch", "merge_branch", "merge_entities", "split_entity"]))
    branch = draw(st.sampled_from(["main", "b2"]))
    try:
        if kind == "assert":
            if branch != "main" and "b2" not in lib.branches():
                lib.create_branch("b2")
            fid = lib.assert_fact(
                draw(st.sampled_from(ENTITIES)), draw(st.sampled_from(PREDICATES)),
                draw(st.integers(0, 9)), "2026-03-01", branch=branch)
            ids.append(fid)
        elif kind in ("correct", "retract") and ids:
            fid = draw(st.sampled_from(ids))
            fact = lib.get_fact(fid)
            if fact and fact["superseded_at"] is None:
                if kind == "correct":
                    ids.append(lib.correct_fact(fid, draw(st.integers(0, 9))))
                else:
                    lib.retract_fact(fid)
        elif kind == "derive":
            lib.derive("count_facts", {}, branch=branch if branch in lib.branches()
                       else "main")
        elif kind == "branch" and "b2" not in lib.branches():
            lib.create_branch("b2")
        elif kind == "merge_branch" and "b2" in lib.branches():
            lib.merge_branch("b2")
        elif kind == "merge_entities":
            a, b = draw(st.sampled_from(ENTITIES)), draw(st.sampled_from(ENTITIES))
            if a != b:
                lib.add_entity(a)
                lib.add_entity(b)
                if lib.resolve_entity(a) != lib.resolve_entity(b):
                    lib.merge_entities(a, b)
        elif kind == "split_entity":
            merged = [e for e in lib.entities() if not e["merged_into"]]
            dropped = [e for e in lib.entities() if e["merged_into"]]
            if dropped:
                drop = draw(st.sampled_from(dropped))
                lib.split_entity(drop["merged_into"], drop["id"])
    except (MemoryLibError, NotFound):
        pass


@given(st.data())
@settings(max_examples=40, deadline=None,
          suppress_health_check=list(HealthCheck))
def test_replay_always_reproduces_state(data):
    lib = MemoryLibrary(clock=ManualClock())
    ids: list[str] = []
    for _ in range(data.draw(st.integers(1, 30))):
        random_op(data.draw, lib, ids)
        lib.clock.advance(minutes=1)
    assert lib.replay().snapshot() == lib.snapshot()


@given(st.data())
@settings(max_examples=40, deadline=None,
          suppress_health_check=list(HealthCheck))
def test_disagreement_always_surfaces_as_exactly_one_open_conflict(data):
    lib = MemoryLibrary(clock=ManualClock())
    ids: list[str] = []
    for _ in range(data.draw(st.integers(1, 30))):
        random_op(data.draw, lib, ids)
        lib.clock.advance(minutes=1)

    for entity in ENTITIES:
        entity_id = lib.resolve_entity(entity)
        if entity_id is None:
            continue
        for predicate in PREDICATES:
            current = lib.current_facts("main", entity_id=entity_id,
                                        predicate=predicate)
            distinct = {f["value"] for f in current}
            open_conflicts = [
                c for c in lib.conflicts("main", open_only=True)
                if c["entity_id"] == entity_id and c["predicate"] == predicate]
            if len(distinct) >= 2:
                assert len(open_conflicts) == 1
            else:
                assert open_conflicts == []


@given(st.data())
@settings(max_examples=40, deadline=None,
          suppress_health_check=list(HealthCheck))
def test_valid_conclusions_only_rest_on_live_supports(data):
    lib = MemoryLibrary(clock=ManualClock())
    ids: list[str] = []
    for _ in range(data.draw(st.integers(1, 30))):
        random_op(data.draw, lib, ids)
        lib.clock.advance(minutes=1)

    for conclusion in lib.conclusions("main", include_closed=True):
        if conclusion["status"] != "valid":
            continue
        for support in conclusion["supports"]:
            if support["kind"] == "fact":
                fact = lib.get_fact(support["id"])
                assert fact is not None
                assert fact["status"] == "active"
                assert fact["superseded_at"] is None
            else:
                inner = lib.get_conclusion(support["id"])
                assert inner is not None and inner["status"] == "valid"


@given(st.data())
@settings(max_examples=40, deadline=None,
          suppress_health_check=list(HealthCheck))
def test_recorded_history_is_append_only(data):
    """Time travel never shows a fact before it was recorded."""
    lib = MemoryLibrary(clock=ManualClock())
    ids: list[str] = []
    for _ in range(data.draw(st.integers(1, 20))):
        random_op(data.draw, lib, ids)
        lib.clock.advance(minutes=1)

    for fact in lib.current_facts():
        before = lib.knowledge_at("2026-03-01T08:59:00")  # clock start - 1min
        assert fact["id"] not in {f["id"] for f in before}
        assert json.dumps(fact["value"])  # values stay JSON-decodable
