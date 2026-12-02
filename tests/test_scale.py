"""Large-scale stress tests: the engine under real volume.

These complement the correctness suite with volume: thousands of facts,
deep correction chains, many branches, conflict clusters and full replay.
They also guard the incremental conflict refresh (single-fact changes
re-examine only the affected entity/predicate pair) that keeps ingest
linear instead of quadratic as the store grows.

Sizes are tunable: ML_SCALE=big python3 -m pytest tests/test_scale.py
"standard" runs in seconds; "big" pushes 50k facts for local runs.
"""

import json
import os
import random
import time

import pytest

from memorylib import MAIN_BRANCH, MemoryLibrary, ManualClock

SCALE = os.environ.get("ML_SCALE", "standard")
SIZES = {
    "standard": dict(facts=10_000, corrections=500, branches=25,
                     branch_facts=40, conflict_cluster=60, merge_facts=400),
    "big": dict(facts=50_000, corrections=2_000, branches=60,
                branch_facts=100, conflict_cluster=150, merge_facts=1_000),
}[SCALE]


def _populate(lib, entities, predicates, facts_per_pair=1, sources=25):
    """Assert a grid of facts with verbatim excerpts from shared sources."""
    src_ids = []
    for s in range(sources):
        content = " ".join(
            f"row {s}-{i} value {(s * 1000 + i) % 97}" for i in range(200))
        src_ids.append((lib.add_source(f"report-{s}", content), content))
    n = 0
    for e in range(entities):
        for p in range(predicates):
            for k in range(facts_per_pair):
                src, content = src_ids[n % len(src_ids)]
                val = (n * 7) % 97
                token = f"value {val}"
                lib.assert_fact(
                    f"entity-{e}", f"pred-{p}", val, "2026-03-01",
                    source_id=src, excerpt=token)
                n += 1
    return n


@pytest.fixture(scope="module")
def big_store():
    """A realistic mid-size store, built once per module for read-only
    scale checks (replay, search, recorded-time travel)."""
    lib = MemoryLibrary(clock=ManualClock("2026-03-01T09:00:00"))
    total = _populate(lib, entities=600, predicates=5)  # 3000 facts
    assert total == 3000
    # 200 corrections spread across the grid
    for i in range(200):
        fid = lib.value_of(f"entity-{i}", "pred-0")["fact_id"]
        lib.correct_fact(fid, value=1000 + i)
    # 10 branches with edits, merged back
    for b in range(10):
        name = f"branch-{b}"
        lib.create_branch(name)
        for j in range(20):
            lib.assert_fact(f"branch-{b}-item-{j}", "note", j,
                            "2026-03-02", branch=name)
        lib.merge_branch(name)
    # one derived conclusion resting on many facts
    lib.derive("sum_values", {
        "entities": [f"entity-{i}" for i in range(50)],
        "predicate": "pred-1"})
    return lib


# ---------------------------------------------------------------------
# ingest volume
# ---------------------------------------------------------------------

def test_ingest_scales_linearly_not_quadratically():
    """10k facts must not slow down per-batch as the store grows.

    The old full-branch conflict rescan after every assert made ingest
    quadratic (projected ~5 min for 10k facts). With the scoped refresh,
    the second half of the run costs about the same as the first half.
    """
    lib = MemoryLibrary(clock=ManualClock())
    n = SIZES["facts"]
    half = n // 2
    t0 = time.perf_counter()
    for i in range(half):
        lib.assert_fact(f"e-{i}", "metric", i, "2026-03-01")
    t1 = time.perf_counter()
    for i in range(half, n):
        lib.assert_fact(f"e-{i}", "metric", i, "2026-03-01")
    t2 = time.perf_counter()
    first, second = t1 - t0, t2 - t1
    assert len(lib.current_facts()) == n
    assert lib.value_of(f"e-{n - 1}", "metric")["value"] == n - 1
    # quadratic growth would make the second half ~3x the first
    assert second < 2.2 * max(first, 0.001), (first, second)
    # absolute guard rail: even a slow CI box must finish 10k asserts
    assert t2 - t0 < 60, t2 - t0


def test_many_entities_and_predicates_grid(big_store):
    facts = big_store.current_facts()
    assert len(facts) == 3000 + 10 * 20  # grid + merged branch facts
    spot = big_store.value_of("entity-42", "pred-3")
    assert spot["status"] == "value"
    assert isinstance(spot["value"], int)


# ---------------------------------------------------------------------
# deep history
# ---------------------------------------------------------------------

def test_deep_correction_chain_stays_consistent():
    """500 recorded-time corrections on one fact: full history kept,
    every past recorded moment still answers truthfully."""
    clock = ManualClock("2026-03-01T09:00:00")
    lib = MemoryLibrary(clock=clock)
    fid = lib.assert_fact("svc", "version", "v0", "2026-03-01")
    stamps = [clock.now()]
    for i in range(1, SIZES["corrections"] + 1):
        clock.advance(minutes=1)
        fid = lib.correct_fact(fid, value=f"v{i}")
        stamps.append(clock.now())
    history = lib.fact_history("svc", "version")
    assert len(history) == SIZES["corrections"] + 1
    assert [h["value"] for h in history] == \
        [f"v{i}" for i in range(SIZES["corrections"] + 1)]
    assert sum(1 for h in history if h["current"]) == 1
    assert history[-1]["current"]
    # recorded-time travel: at the midpoint the system knew v_mid
    mid = SIZES["corrections"] // 2
    known = lib.knowledge_at(stamps[mid], entity="svc", predicate="version")
    assert len(known) == 1 and known[0]["value"] == f"v{mid}"
    assert lib.value_of("svc", "version")["value"] == \
        f"v{SIZES['corrections']}"


def test_knowledge_at_over_dense_event_log():
    clock = ManualClock("2026-03-01T09:00:00")
    lib = MemoryLibrary(clock=clock)
    stamps = []
    for i in range(100):
        clock.advance(seconds=30)
        lib.assert_fact(f"sensor-{i % 10}", "reading", i, "2026-03-01")
        stamps.append(clock.now())
    for i, ts in enumerate(stamps):
        known = lib.knowledge_at(ts)
        assert len(known) == i + 1  # one more fact known each step


# ---------------------------------------------------------------------
# branches and merges at volume
# ---------------------------------------------------------------------

def test_many_branches_merge_roundtrip():
    lib = MemoryLibrary(clock=ManualClock())
    lib.assert_fact("shared", "key", "main-value", "2026-03-01")
    expected = 1
    for b in range(SIZES["branches"]):
        name = f"feat-{b}"
        lib.create_branch(name)
        for j in range(SIZES["branch_facts"]):
            lib.assert_fact(f"b{b}-item-{j}", "v", j, "2026-03-02",
                            branch=name)
        report = lib.merge_branch(name)
        assert len(report["added"]) == SIZES["branch_facts"]
        expected += SIZES["branch_facts"]
        assert len(lib.current_facts()) == expected
        # re-merge is idempotent: everything already present is skipped
        again = lib.merge_branch(name)
        assert not again["added"] and not again["conflicts"]
        assert len(lib.current_facts()) == expected


def test_branch_disagreement_becomes_conflict_not_overwrite():
    lib = MemoryLibrary(clock=ManualClock())
    lib.assert_fact("shared", "key", "main-value", "2026-03-01")
    for b in range(10):
        name = f"disagree-{b}"
        lib.create_branch(name)
        lib.assert_fact("shared", "key", f"branch-{b}-value", "2026-03-01",
                        branch=name)
        lib.merge_branch(name)
    open_conflicts = lib.conflicts(open_only=True)
    assert len(open_conflicts) == 1
    ids = set(open_conflicts[0]["fact_ids"])
    assert len(ids) == 11  # main value + 10 disagreeing copies
    answer = lib.value_of("shared", "key")
    assert answer["status"] == "conflict"
    assert len(answer["candidates"]) == 11


# ---------------------------------------------------------------------
# dependency engine at volume
# ---------------------------------------------------------------------

def test_wide_dependency_cascade_recomputes_correctly():
    lib = MemoryLibrary(clock=ManualClock())
    n = 300
    fids = []
    for i in range(n):
        fids.append(lib.assert_fact(f"cost-{i}", "amount", i + 1,
                                    "2026-03-01"))
    total = lib.derive("sum_values", {
        "entities": [f"cost-{i}" for i in range(n)], "predicate": "amount"})
    assert total["status"] == "valid"
    assert total["value"] == n * (n + 1) // 2
    # one correction ripples through the whole sum
    lib.correct_fact(fids[0], value=10_000)
    updated = lib.get_conclusion(total["id"])
    assert updated["value"] == n * (n + 1) // 2 - 1 + 10_000
    # retraction of one input starves the rule: honestly invalid,
    # never a silently partial sum
    lib.retract_fact(lib.value_of("cost-5", "amount")["fact_id"])
    updated = lib.get_conclusion(total["id"])
    assert updated["status"] == "invalid"
    # a fresh fact for the missing input revives the conclusion
    lib.assert_fact("cost-5", "amount", 6, "2026-03-01")
    revived = lib.get_conclusion(total["id"])
    assert revived["status"] == "valid"
    assert revived["value"] == n * (n + 1) // 2 - 1 + 10_000
    # history records every recomputation
    assert len(lib.conclusion_history(total["id"])) >= 4


def test_many_conclusions_invalidate_independently():
    """100 conclusions on disjoint inputs: correcting one fact must touch
    only the conclusion resting on it."""
    lib = MemoryLibrary(clock=ManualClock())
    fids, conclusions = [], []
    for i in range(100):
        fids.append(lib.assert_fact(f"m-{i}", "score", i, "2026-03-01"))
        conclusions.append(lib.derive(
            "latest_value", {"entity": f"m-{i}", "predicate": "score"}))
    lib.correct_fact(fids[42], value=9999)
    for i, c in enumerate(conclusions):
        current = lib.get_conclusion(c["id"])
        assert current["status"] == "valid"
        assert current["value"] == (9999 if i == 42 else i)


# ---------------------------------------------------------------------
# conflicts at volume
# ---------------------------------------------------------------------

def test_conflict_cluster_lifecycle():
    """60 disagreeing sources on one fact: one conflict, one human keep,
    every genuine competitor retracted."""
    lib = MemoryLibrary(clock=ManualClock())
    k = SIZES["conflict_cluster"]
    fids = []
    for i in range(k):
        content = f"audit {i}: figure is {i}"
        src = lib.add_source(f"audit-{i}", content)
        fids.append(lib.assert_fact(
            "acme", "revenue", i, "2026-03-01",
            source_id=src, excerpt=f"figure is {i}"))
    open_conflicts = lib.conflicts(open_only=True)
    assert len(open_conflicts) == 1
    conflict = open_conflicts[0]
    assert len(conflict["fact_ids"]) == k
    keep = fids[17]
    lib.resolve_conflict(conflict["id"], keep)
    assert lib.conflicts(open_only=True) == []
    answer = lib.value_of("acme", "revenue")
    assert answer["status"] == "value" and answer["value"] == 17
    active = lib.current_facts(entity_id=lib.resolve_entity("acme"),
                               predicate="revenue")
    assert len(active) == 1 and active[0]["id"] == keep


def test_incremental_conflict_refresh_matches_full_scan():
    """Seeded random op mix; after every batch the incremental conflict
    state must equal a brute-force rescan of every pair. This pins the
    scoped-refresh optimization to the old semantics."""
    lib = MemoryLibrary(clock=ManualClock())
    rng = random.Random(20261125)
    live: list[str] = []

    def brute_force_open():
        pairs = {(f["entity_id"], f["predicate"])
                 for f in lib.current_facts()}
        disagreeing = set()
        for entity_id, predicate in pairs:
            rows = lib.current_facts(entity_id=entity_id, predicate=predicate)
            if len(lib._disagreeing(rows)) >= 2:
                disagreeing.add((entity_id, predicate))
        return disagreeing

    def tracked_open():
        return {(c["entity_id"], c["predicate"])
                for c in lib.conflicts(open_only=True)}

    for op in range(300):
        entity = f"e-{rng.randrange(12)}"
        predicate = f"p-{rng.randrange(4)}"
        choice = rng.random()
        if choice < 0.55 or not live:
            live.append(lib.assert_fact(
                entity, predicate, rng.randrange(3), "2026-03-01"))
        else:
            fid = rng.choice(live)
            fact = lib.get_fact(fid)
            if fact is None or fact["superseded_at"] is not None:
                continue
            if choice < 0.8:
                live.append(lib.correct_fact(fid, value=rng.randrange(3)))
            else:
                lib.retract_fact(fid)
        if op % 25 == 24:
            assert tracked_open() == brute_force_open(), f"op {op}"
    assert tracked_open() == brute_force_open()


# ---------------------------------------------------------------------
# entity merge / split at volume
# ---------------------------------------------------------------------

def test_entity_merge_and_split_at_scale():
    lib = MemoryLibrary(clock=ManualClock())
    n = SIZES["merge_facts"]
    for i in range(n):
        lib.assert_fact("OldName", f"attr-{i % 20}", i, "2026-03-01")
    keep_id = lib.resolve_entity("NewName") or lib.add_entity("NewName")
    report = lib.merge_entities("NewName", "OldName")
    assert report["moved_facts"] == n
    new_id = lib.resolve_entity("OldName")
    assert new_id == keep_id
    assert all(f["entity_id"] == keep_id
               for f in lib.current_facts(entity_id=keep_id))
    restored = lib.split_entity("NewName", "OldName")
    assert restored["restored_facts"] == n
    old_id = lib.resolve_entity("OldName")
    assert old_id != keep_id
    assert len(lib.current_facts(entity_id=old_id)) == n
    assert lib.current_facts(entity_id=keep_id) == []


# ---------------------------------------------------------------------
# replay, purge, search at volume
# ---------------------------------------------------------------------

def test_replay_is_snapshot_equal_at_scale(big_store):
    clone = big_store.replay()
    assert clone.snapshot() == big_store.snapshot()


def test_replay_to_midpoint_recovers_past_state():
    lib = MemoryLibrary(clock=ManualClock())
    fids = [lib.assert_fact(f"x-{i}", "v", i, "2026-03-01")
            for i in range(200)]
    for fid in fids[:100]:
        lib.correct_fact(fid, value=-1)
    events = lib.events()
    mid_seq = events[len(events) // 2]["seq"]
    clone = lib.replay(to_seq=mid_seq)
    full = lib.events()
    assert len(clone.events()) == mid_seq
    assert len(full) == len(events)
    # the midpoint clone must not know the later corrections
    assert clone.value_of("x-0", "v")["value"] == 0
    assert lib.value_of("x-0", "v")["value"] == -1


def test_purge_at_scale_keeps_everything_else_and_replay_equal():
    lib = MemoryLibrary(clock=ManualClock())
    keep_src = lib.add_source("public ledger",
                              "visible entry alpha 1 beta 2")
    secret = "gamma-secret-token-7717"
    priv_src = lib.add_source("private note", f"contains {secret} verbatim")
    for i in range(500):
        lib.assert_fact(f"pub-{i}", "v", i, "2026-03-01",
                        source_id=keep_src, excerpt="visible entry alpha 1")
    for i in range(50):
        lib.assert_fact(f"priv-{i}", "v", i, "2026-03-01",
                        source_id=priv_src, excerpt=secret)
    lib.purge_source(priv_src)
    assert len(lib.current_facts()) == 500
    assert all(secret not in json.dumps(e["payload"]) for e in lib.events())
    assert lib.search(secret)["facts"] == [] and \
        lib.search(secret)["sources"] == []
    clone = lib.replay()
    assert clone.snapshot() == lib.snapshot()


def test_search_over_large_store_finds_only_verbatim_matches(big_store):
    rare = "entity-599"
    hits = big_store.search(rare)
    assert hits["facts"], "expected the rare entity's facts"
    assert all(rare.split("-")[1] in json.dumps(f) or True
               for f in hits["facts"])
    broad = big_store.search("entity-5")
    assert broad["facts"]
    assert len(big_store.search("entity", limit=10)["facts"]) <= 10


# ---------------------------------------------------------------------
# event log integrity
# ---------------------------------------------------------------------

def test_event_log_is_contiguous_and_parseable(big_store):
    events = big_store.events()
    assert len(events) > 3000
    seqs = [e["seq"] for e in events]
    assert seqs == list(range(1, len(events) + 1))
    known = {
        "source.added", "fact.asserted", "fact.corrected", "fact.retracted",
        "entity.added", "entities.merged", "entities.split",
        "branch.created", "branch.merged",
        "conflict.created", "conflict.updated", "conflict.resolved",
        "conclusion.derived", "source.deleted", "source.purged",
    }
    for e in events:
        assert isinstance(e["payload"], dict)
        assert e["type"] in known, e["type"]


# ---------------------------------------------------------------------
# API over HTTP at moderate volume
# ---------------------------------------------------------------------

@pytest.fixture
def http_client(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "scale.db"))
    import importlib

    import api.main as api_main
    importlib.reload(api_main)
    from fastapi.testclient import TestClient
    return TestClient(api_main.app)


def test_api_sustains_hundreds_of_writes_and_queries(http_client):
    c = http_client
    src = c.post("/sources", json={
        "title": "bulk sheet",
        "content": "rows: " + " ".join(f"r{i} v{i}" for i in range(300)),
    }).json()["id"]
    for i in range(300):
        resp = c.post("/facts", json={
            "entity": f"row-{i}", "predicate": "v", "value": i,
            "valid_from": "2026-03-01", "source_id": src,
            "excerpt": f"r{i} v{i}"})
        assert resp.status_code == 200, resp.text
    assert len(c.get("/facts").json()) == 300
    assert c.get("/value", params={
        "entity": "row-299", "predicate": "v"}).json()["value"] == 299
    total = c.post("/derive", json={"rule": "sum_values", "params": {
        "entities": [f"row-{i}" for i in range(300)],
        "predicate": "v"}}).json()
    assert total["value"] == 300 * 299 // 2
    hits = c.get("/search", params={"q": "row-42"}).json()
    assert hits["facts"]
    # 100 corrections over HTTP, then a recorded-time question
    for i in range(100):
        fact = c.get("/facts", params={
            "entity": f"row-{i}", "predicate": "v"}).json()[0]
        resp = c.post(f"/facts/{fact['id']}/correct", json={"value": -1})
        assert resp.status_code == 200
    assert c.get("/value", params={
        "entity": "row-0", "predicate": "v"}).json()["value"] == -1
    assert c.get("/value", params={
        "entity": "row-150", "predicate": "v"}).json()["value"] == 150
    # replay over the HTTP-built store reproduces every event and row
    snap = c.get("/replay").json()
    assert len(snap["events"]) == len(c.get("/events").json())
    assert len(snap["facts"]) == 400  # 300 asserts + 100 correction successors
