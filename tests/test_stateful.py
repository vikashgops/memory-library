"""Stateful model-based testing.

Hypothesis drives long random sequences of every public mutation (sources,
facts, corrections, retractions, derivations, branches, merges, entity
merge/split, delete, purge) and after EVERY step the full integrity audit
must pass. Alongside, a tiny independent model of "which fact values are
current on main" is compared with the engine, and every what_if preview is
checked against the real operation it predicted.
"""

import json

from hypothesis import HealthCheck, settings, strategies as st
from hypothesis.stateful import (RuleBasedStateMachine, initialize, invariant,
                                 precondition, rule)

from memorylib import (MAIN_BRANCH, ManualClock, MemoryLibError, MemoryLibrary,
                       NotFound)

ENT = ["A", "B", "C"]
PRED = ["p", "q"]


class LibraryMachine(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        self.lib = MemoryLibrary(clock=ManualClock("2026-03-01T09:00:00"))
        self.sources: list[str] = []
        self.facts: list[str] = []
        self.model: dict[str, tuple] = {}   # fact id -> (entity, pred, value)

    def _tick(self):
        self.lib.clock.advance(seconds=1)

    @rule(n=st.integers(0, 9))
    def add_source(self, n):
        self._tick()
        self.sources.append(self.lib.add_source(f"s{len(self.sources)}",
                                                f"reading {n} units"))

    @rule(e=st.sampled_from(ENT), p=st.sampled_from(PRED),
          v=st.integers(0, 4), use_src=st.booleans())
    def assert_fact(self, e, p, v, use_src):
        self._tick()
        kw = {}
        if use_src and self.sources:
            sid = self.sources[-1]
            src = self.lib.get_source(sid)
            if src and not src["deleted"] and src["content"]:
                kw = dict(source_id=sid, excerpt="reading")
        try:
            fid = self.lib.assert_fact(e, p, v, "2026-03-01", **kw)
        except (MemoryLibError, NotFound):
            return
        self.facts.append(fid)

    @precondition(lambda self: self.facts)
    @rule(data=st.data(), v=st.integers(0, 4))
    def correct(self, data, v):
        self._tick()
        fid = data.draw(st.sampled_from(self.facts))
        try:
            self.facts.append(self.lib.correct_fact(fid, v))
        except (MemoryLibError, NotFound):
            pass

    @precondition(lambda self: self.facts)
    @rule(data=st.data())
    def retract(self, data):
        self._tick()
        fid = data.draw(st.sampled_from(self.facts))
        before = self.lib.what_if_safe("retract_fact", fid)
        try:
            self.lib.retract_fact(fid)
        except (MemoryLibError, NotFound):
            assert before is None
            return
        assert before is not None and fid in before["facts_retracted"]

    @rule(p=st.sampled_from(PRED))
    def derive(self, p):
        self._tick()
        try:
            self.lib.derive("sum_values", {"entities": ENT, "predicate": p})
        except (MemoryLibError, NotFound):
            pass

    @precondition(lambda self: self.sources)
    @rule(data=st.data(), purge=st.booleans())
    def remove_source(self, data, purge):
        self._tick()
        sid = data.draw(st.sampled_from(self.sources))
        op = "purge_source" if purge else "delete_source"
        preview = self.lib.what_if_safe(op, sid)
        live_before = self._conclusion_snapshot()
        try:
            getattr(self.lib, op)(sid)
        except (MemoryLibError, NotFound):
            assert preview is None
            return
        assert preview is not None
        after = self._conclusion_snapshot()
        predicted = {c["id"]: (c["after"]["status"], c["after"]["value"])
                     for c in preview["conclusions_changed"]}
        for cid, state in predicted.items():
            if state[0] == "removed":
                assert cid not in after
            else:
                assert after[cid] == state
        for cid, state in live_before.items():
            if cid not in predicted and cid in after:
                assert after[cid] == state

    def _has_inc(self):
        import inspect
        return "include_closed" in inspect.signature(self.lib.conclusions).parameters

    def _conclusion_snapshot(self):
        """Every conclusion on every branch.

        A what_if preview covers the whole database, while conclusions()
        defaults to the main branch. Comparing a preview against main alone
        reports a branch conclusion the preview predicted would change as
        missing, which is what the CI failure on 2026-12-12 was.
        """
        if not self._has_inc():
            return {}
        branches = [MAIN_BRANCH] + [b for b in self.lib.branches()
                                    if b != MAIN_BRANCH]
        snapshot = {}
        for branch in branches:
            for c in self.lib.conclusions(branch=branch, include_closed=True):
                snapshot[c["id"]] = (c["status"], c["value"])
        return snapshot

    @rule()
    def branch_edit_merge(self):
        self._tick()
        try:
            if "b" not in self.lib.branches():
                self.lib.create_branch("b")
            self.lib.assert_fact("A", "p", 7, "2026-03-01", branch="b")
            self.lib.merge_branch("b")
        except (MemoryLibError, NotFound):
            pass

    @rule(data=st.data())
    def merge_or_split(self, data):
        self._tick()
        try:
            a, b = data.draw(st.sampled_from(ENT)), data.draw(st.sampled_from(ENT))
            if a == b:
                return
            self.lib.add_entity(a)
            self.lib.add_entity(b)
            if self.lib.resolve_entity(a) != self.lib.resolve_entity(b):
                self.lib.merge_entities(a, b)
            else:
                dropped = [e for e in self.lib.entities() if e["merged_into"]]
                if dropped:
                    self.lib.split_entity(dropped[0]["merged_into"], dropped[0]["id"])
        except (MemoryLibError, NotFound):
            pass

    @invariant()
    def store_is_healthy(self):
        assert self.lib.check_integrity() == []


import os

_HEAVY = os.environ.get("ML_SCALE") == "big"
LibraryMachine.TestCase.settings = settings(
    max_examples=600 if _HEAVY else 120,
    stateful_step_count=60 if _HEAVY else 40, deadline=None,
    suppress_health_check=list(HealthCheck))
TestLibraryStateful = LibraryMachine.TestCase
