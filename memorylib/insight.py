"""Read-only analysis on top of the engine: dry runs and self-audit.

Two features live here, both built on the same guarantee the rest of the
library gives: the event log is the truth, and the live tables can be
rebuilt from it at any time.

* ``what_if`` answers "what would break if..." WITHOUT touching the real
  store. It replays the log into a throwaway copy, applies the change there,
  and diffs the two worlds. Because it uses the real code path, the
  preview cannot drift from what the real operation would do.

* ``check_integrity`` audits the store against its own invariants (replay
  equality, evidence still verbatim, supports exist, one open conflict per
  disagreement, contiguous event log, SQLite's own integrity check) and
  returns a list of human-readable violations. Empty list = healthy.
"""

from __future__ import annotations

import json

from .clock import ManualClock
from .errors import MemoryLibError, NotFound

WHAT_IF_OPERATIONS = ("delete_source", "purge_source", "retract_fact")


class InsightMixin:
    # ------------------------------------------------------------------
    # what-if (dry run)
    # ------------------------------------------------------------------

    def _fork(self):
        """A throwaway, fully writable copy of the current state."""
        fork = self.replay()
        fork._replaying = False
        last = self._one_row("SELECT max(recorded_at) AS t FROM events")
        fork.clock = ManualClock(last["t"] if last and last["t"]
                                 else "2026-03-01T00:00:00")
        fork.clock.advance(seconds=1)
        return fork

    def what_if(self, operation: str, target: str) -> dict:
        """Preview an operation. Nothing in this store changes.

        ``operation`` is one of ``delete_source``, ``purge_source`` or
        ``retract_fact``; ``target`` is the source or fact id. Returns the
        facts that would be retracted or removed, every conclusion whose
        status or value would change (with before and after), and the
        conflicts that would open or close. Raises ``NotFound`` for an
        unknown target, exactly like the real operation would.
        """
        if operation not in WHAT_IF_OPERATIONS:
            raise MemoryLibError(
                f"unknown what-if operation {operation!r}; "
                f"choose one of {', '.join(WHAT_IF_OPERATIONS)}")
        if operation == "retract_fact":
            fact = self.get_fact(target)
            if fact is None:
                raise NotFound(f"fact {target}")
        else:
            src = self.get_source(target)
            # a retracted source can still be purged; only delete refuses it
            if src is None or (src["deleted"] and operation == "delete_source"):
                raise NotFound(f"source {target}")
        before = self._world()
        events_before = self._one_row("SELECT count(*) AS n FROM events")["n"]
        fork = self._fork()
        if operation == "delete_source":
            fork.delete_source(target, actor="what-if")
        elif operation == "purge_source":
            fork.purge_source(target, actor="what-if")
        else:
            fork.retract_fact(target, actor="what-if")
        after = fork._world()
        return {
            "operation": operation,
            "target": target,
            "changes_store": False,
            "events_in_store": events_before,
            **self._diff_worlds(before, after),
        }

    def what_if_safe(self, operation: str, target: str):
        """Like ``what_if`` but returns None instead of raising when the
        real operation would be refused (unknown or already-gone target)."""
        try:
            return self.what_if(operation, target)
        except (NotFound, MemoryLibError):
            return None

    def _world(self) -> dict:
        facts = {f["id"]: f for f in self._rows("SELECT * FROM facts")}
        conclusions = {}
        for row in self._rows("SELECT * FROM conclusions"):
            self._decode_conclusion(row)
            conclusions[row["id"]] = row
        conflicts = {c["id"]: c for c in self._rows("SELECT * FROM conflicts")}
        return {"facts": facts, "conclusions": conclusions,
                "conflicts": conflicts,
                "entities": {e["id"] for e in self._rows("SELECT id FROM entities")}}

    @staticmethod
    def _diff_worlds(before: dict, after: dict) -> dict:
        def active(f):
            return f["status"] == "active" and f["superseded_at"] is None

        retracted, removed = [], []
        for fid, f in before["facts"].items():
            if not active(f):
                continue
            if fid not in after["facts"]:
                removed.append(fid)
            elif not active(after["facts"][fid]):
                retracted.append(fid)
        changed = []
        for cid, c in before["conclusions"].items():
            n = after["conclusions"].get(cid)
            if n is None:
                changed.append({"id": cid, "rule": c["rule"],
                                "params": c["params"], "branch": c["branch"],
                                "before": {"status": c["status"], "value": c["value"]},
                                "after": {"status": "removed", "value": None},
                                "reason": "removed by purge"})
            elif (n["status"], n["value"]) != (c["status"], c["value"]):
                changed.append({"id": cid, "rule": c["rule"],
                                "params": c["params"], "branch": c["branch"],
                                "before": {"status": c["status"], "value": c["value"]},
                                "after": {"status": n["status"], "value": n["value"]},
                                "reason": n["reason"]})
        def open_ids(world):
            return {i for i, c in world["conflicts"].items()
                    if c["status"] == "open"}
        return {
            "facts_retracted": sorted(retracted),
            "facts_removed": sorted(removed),
            "conclusions_changed": changed,
            "entities_removed": sorted(before["entities"] - after["entities"]),
            "conflicts_opened": len(open_ids(after) - open_ids(before)),
            "conflicts_closed": len(open_ids(before) - open_ids(after)),
        }

    # ------------------------------------------------------------------
    # integrity audit
    # ------------------------------------------------------------------

    def check_integrity(self, replay: bool = True) -> list[str]:
        """Audit the store. Returns violations (empty list = healthy).

        ``replay=False`` skips the full rebuild-and-compare, which is the
        only check that costs time proportional to the whole history.
        """
        problems: list[str] = []
        problems += self._check_sqlite()
        problems += self._check_event_log()
        problems += self._check_evidence()
        problems += self._check_supports()
        problems += self._check_conflicts()
        if replay:
            problems += self._check_replay_equal()
        return problems

    def _check_sqlite(self) -> list[str]:
        out = [r[0] for r in self.conn.execute("PRAGMA integrity_check")]
        fk = list(self.conn.execute("PRAGMA foreign_key_check"))
        res = [] if out == ["ok"] else [f"sqlite integrity_check: {x}" for x in out]
        if fk:
            res.append(f"sqlite foreign_key_check: {len(fk)} violations")
        return res

    def _check_event_log(self) -> list[str]:
        seqs = [r["seq"] for r in self._rows("SELECT seq FROM events ORDER BY seq")]
        out = []
        if seqs and seqs != sorted(set(seqs)):
            out.append("event log has duplicate sequence numbers")
        stamps = [r["recorded_at"] for r in
                  self._rows("SELECT recorded_at FROM events ORDER BY seq")]
        if stamps != sorted(stamps):
            out.append("event log recorded_at goes backwards")
        for r in self._rows("SELECT seq, payload FROM events"):
            try:
                json.loads(r["payload"])
            except ValueError:
                out.append(f"event {r['seq']} has an unreadable payload")
        return out

    def _check_evidence(self) -> list[str]:
        out = []
        sources = {s["id"]: s for s in self._rows("SELECT * FROM sources")}
        for f in self._rows("SELECT * FROM facts WHERE source_id IS NOT NULL"):
            src = sources.get(f["source_id"])
            if src is None:
                out.append(f"fact {f['id']} cites missing source {f['source_id']}")
            elif (f["excerpt"] and not src["deleted"] and src["content"]
                  and f["excerpt"] not in src["content"]):
                out.append(f"fact {f['id']} excerpt is not in source {src['id']}")
            elif src["deleted"] and (src["content"] is not None
                                     or f["excerpt"] is not None):
                out.append(f"deleted source {src['id']} still leaves content behind")
        return out

    def _check_supports(self) -> list[str]:
        out = []
        fact_status = {f["id"]: (f["status"], f["superseded_at"]) for f in
                       self._rows("SELECT id, status, superseded_at FROM facts")}
        conc = {c["id"]: c["status"] for c in
                self._rows("SELECT id, status FROM conclusions")}
        for c in self._rows("SELECT id, status, supports FROM conclusions"):
            for s in json.loads(c["supports"]):
                if s["kind"] == "fact":
                    st = fact_status.get(s["id"])
                    if st is None:
                        out.append(f"conclusion {c['id']} rests on missing fact {s['id']}")
                    elif c["status"] == "valid" and (
                            st[0] != "active" or st[1] is not None):
                        out.append(f"valid conclusion {c['id']} rests on "
                                   f"dead fact {s['id']}")
                elif s["id"] not in conc:
                    out.append(f"conclusion {c['id']} rests on missing "
                               f"conclusion {s['id']}")
        return out

    def _check_conflicts(self) -> list[str]:
        out = []
        seen: dict = {}
        for c in self._rows("SELECT * FROM conflicts WHERE status = 'open'"):
            key = (c["branch"], c["entity_id"], c["predicate"])
            if key in seen:
                out.append(f"two open conflicts for {key}")
            seen[key] = c["id"]
            if len(json.loads(c["fact_ids"])) < 2:
                out.append(f"conflict {c['id']} has fewer than two facts")
        return out

    def _check_replay_equal(self) -> list[str]:
        live, rebuilt = self.snapshot(), self.replay().snapshot()
        return [f"replay differs from live state in table {t}"
                for t in live if live[t] != rebuilt[t]]
