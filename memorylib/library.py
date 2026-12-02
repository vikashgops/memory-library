"""MemoryLibrary - a version-controlled reasoning database.

One class is the whole public API. Everything it stores can be rebuilt from
the append-only event log, every answer carries a proof back to its sources,
and nothing is ever silently overwritten: corrections create new bitemporal
versions, disagreements become explicit conflicts, and deleted sources scrub
their private content out of every table *and* the event log itself.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections import deque
from contextlib import contextmanager

from . import db as dbmod
from .clock import ManualClock, SystemClock, normalize_ts
from .errors import (BranchExists, ConflictedValue, InsufficientEvidence,
                     MemoryLibError, NotFound)
from .insight import InsightMixin
from .rules import BUILTIN_RULES, ReadView

MAIN_BRANCH = "main"

# Conclusion status values
VALID, INVALID, CONFLICTED = "valid", "invalid", "conflicted"

# Sentinel so correct_fact can distinguish "leave the value alone" from
# "set the value to JSON null".
_UNSET = object()


class MemoryLibrary(InsightMixin):
    def __init__(self, path: str = ":memory:", clock=None):
        self.path = path
        self.conn = dbmod.connect(path)
        self.clock = clock or SystemClock()
        self.rules: dict = dict(BUILTIN_RULES)
        self._replaying = False
        # Single-writer guard: all mutations funnel through _emit, so one
        # reentrant lock serializes the engine (nested emits included).
        self._lock = threading.RLock()
        self._txn_depth = 0

    @contextmanager
    def _atomic(self):
        """One transaction per public operation, however many events and
        cascades it emits. Nested calls (cascades emitting further events)
        join the outer transaction; only the outermost commits, and any
        failure rolls the whole operation back - a crash can never leave a
        logged event whose effects were not applied, or half a purge."""
        with self._lock:
            top = self._txn_depth == 0
            self._txn_depth += 1
            try:
                yield
                if top:
                    self.conn.commit()
            except BaseException:
                if top:
                    self.conn.rollback()
                raise
            finally:
                self._txn_depth -= 1

    # ------------------------------------------------------------------
    # small helpers
    # ------------------------------------------------------------------

    def _now(self) -> str:
        return self.clock.now()

    @staticmethod
    def _new_id(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:12]}"

    def _rows(self, sql: str, args=()) -> list[dict]:
        # Reads share the one connection with writers and with VACUUM, so
        # they take the same lock; otherwise a read racing a VACUUM fails
        # with "SQL statements in progress".
        with self._lock:
            cur = self.conn.execute(sql, args)
            return [dbmod.row_to_dict(r) for r in cur.fetchall()]

    def _one_row(self, sql: str, args=()) -> dict | None:
        rows = self._rows(sql, args)
        return rows[0] if rows else None

    # ------------------------------------------------------------------
    # event log: the single write path
    # ------------------------------------------------------------------

    def _emit(self, type_: str, branch: str, payload: dict,
              actor: str = "system") -> None:
        """Append an event to the log, then apply it to the tables.

        During replay the log already contains every cascaded effect, so the
        apply step runs with cascading disabled and nothing is re-appended.
        """
        with self._atomic():
            ts = self._now()
            self.conn.execute(
                "INSERT INTO events(type, branch, recorded_at, actor, payload)"
                " VALUES (?,?,?,?,?)",
                (type_, branch, ts, actor, json.dumps(payload)))
            self._apply(type_, branch, payload, ts, cascade=not self._replaying)

    def _apply(self, type_: str, branch: str, payload: dict, ts: str,
               cascade: bool) -> None:
        handler = getattr(self, "_on_" + type_.replace(".", "_"))
        handler(branch, payload, ts, cascade)

    def events(self, type_: str | None = None) -> list[dict]:
        """Return recorded events, optionally filtered by event type.
        """
        sql = "SELECT * FROM events"
        args: tuple = ()
        if type_:
            sql += " WHERE type = ?"
            args = (type_,)
        rows = self._rows(sql + " ORDER BY seq", args)
        for row in rows:
            row["payload"] = json.loads(row["payload"])
        return rows

    # ------------------------------------------------------------------
    # sources
    # ------------------------------------------------------------------

    def add_source(self, title: str, content: str,
                   actor: str = "system") -> str:
        """Register a piece of evidence (a document, feed or note) and return its id.

                ``recorded_at`` defaults to now; pass it to backfill a source the
                library learned about earlier.
        """
        source_id = self._new_id("src")
        self._emit("source.added", MAIN_BRANCH,
                   {"source_id": source_id, "title": title, "content": content},
                   actor=actor)
        return source_id

    def _on_source_added(self, branch, p, ts, cascade):
        self.conn.execute(
            "INSERT OR REPLACE INTO sources(id, title, content, deleted, recorded_at)"
            " VALUES (?,?,?,0,?)",
            (p["source_id"], p["title"], p.get("content"), ts))

    def get_source(self, source_id: str) -> dict | None:
        """Return one source by id, or None when it does not exist.
        """
        return self._one_row("SELECT * FROM sources WHERE id = ?", (source_id,))

    def sources(self) -> list[dict]:
        """Return every source, including deleted ones (history is never erased).
        """
        return self._rows("SELECT * FROM sources ORDER BY recorded_at")

    def delete_source(self, source_id: str, actor: str = "system") -> None:
        """Retraction (not purge): withdraw the source and scrub its content.

        Facts resting on the source are retracted so dependent conclusions
        drop - but the facts, their values, and the full belief history are
        KEPT (knowledge_at and replay can still show that the system once
        believed them; only the raw text is gone). For irreversible removal
        of the values and derived data too, use purge_source.
        """
        source = self.get_source(source_id)
        if source is None or source["deleted"]:
            raise NotFound(f"source {source_id}")
        affected = self._rows(
            "SELECT id, branch FROM facts WHERE source_id = ?", (source_id,))
        with self._atomic():
            self._emit("source.deleted", MAIN_BRANCH, {"source_id": source_id},
                       actor=actor)
            self._scrub_source_content(source, [f["id"] for f in affected])
        self._reclaim_space()

    def _reclaim_space(self) -> None:
        """VACUUM a file-backed database after content removal so scrubbed
        or purged bytes do not linger in free pages of the live file.
        Best-effort, NOT a forensic secure erase: backups, exported copies
        and anything the OS already wrote elsewhere are outside its reach
        (see README, 'What purge does not cover')."""
        if self.path != ":memory:":
            with self._lock:
                if self._txn_depth == 0:
                    self.conn.execute("VACUUM")

    def _on_source_deleted(self, branch, p, ts, cascade):
        self.conn.execute(
            "UPDATE sources SET deleted = 1, content = NULL, title = '[deleted]'"
            " WHERE id = ?", (p["source_id"],))
        self.conn.execute(
            "UPDATE facts SET status = 'retracted', retract_reason = 'source_deleted',"
            " superseded_at = ?"
            " WHERE source_id = ? AND status = 'active' AND superseded_at IS NULL",
            (ts, p["source_id"]))
        if cascade:
            affected = self._rows(
                "SELECT id, branch, entity_id, predicate FROM facts"
                " WHERE source_id = ?", (p["source_id"],))
            by_branch: dict[str, set] = {}
            pairs_by_branch: dict[str, set] = {}
            for fact in affected:
                by_branch.setdefault(fact["branch"], set()).add(fact["id"])
                pairs_by_branch.setdefault(fact["branch"], set()).add(
                    (fact["entity_id"], fact["predicate"]))
            for fact_branch, fact_ids in by_branch.items():
                for pair in pairs_by_branch[fact_branch]:
                    self._refresh_conflicts(fact_branch, pair)
                self._facts_changed(fact_branch, fact_ids)

    def purge_source(self, source_id: str,
                     actor: str = "system") -> dict:
        """Privacy purge: irreversible removal of a source and everything
        that rests ONLY on it.

        Unlike ``delete_source`` (retraction: content scrubbed, facts
        retracted, belief history kept), a purge deletes the derived facts,
        their dependent conclusions (transitively, including conclusions
        whose params name an orphaned entity), orphaned entities and the
        affected conflicts - from the live tables AND from the event log,
        so replay cannot reconstruct any of it. Historical events of a
        SURVIVING conclusion that were computed from purged lineage are
        deleted as well; the conclusion's clean states stay. A marker
        event ``source.purged`` is the only trace that a purge happened.

        Scope: this is a logical removal inside this database file (plus a
        best-effort VACUUM). It is not a forensic secure erase - backups,
        exported copies and OS-level remnants are outside its reach.
        """
        source = self.get_source(source_id)
        if source is None:
            raise NotFound(f"source {source_id}")

        purged_facts = {r["id"] for r in self._rows(
            "SELECT id FROM facts WHERE source_id = ?", (source_id,))}
        orphaned_entities, dead_merge_seqs = self._orphaned_entities(purged_facts)

        # Conclusions whose params NAME an orphaned entity are about the
        # purged subject - lineage, resolved by id/name, never substring.
        names = set(orphaned_entities.values())
        name_affected = set()
        if names:
            for row in self._rows("SELECT id, params FROM conclusions"):
                params = json.loads(row["params"])
                refs = set()
                if isinstance(params.get("entity"), str):
                    refs.add(params["entity"])
                for entity in params.get("entities") or []:
                    refs.add(entity)
                if refs & names:
                    name_affected.add(row["id"])
        # the closure returns downstream dependents; keep the seeds too
        affected_conclusions = name_affected | self._conclusions_resting_on(
            purged_facts | name_affected)

        # conflicts: drop purged facts; drop the conflict if <2 remain
        dropped_conflicts, kept_conflicts = [], {}
        for conflict in self._rows("SELECT * FROM conflicts"):
            remaining = [f for f in json.loads(conflict["fact_ids"])
                         if f not in purged_facts]
            if len(remaining) < 2:
                dropped_conflicts.append(conflict["id"])
            elif remaining != json.loads(conflict["fact_ids"]):
                kept_conflicts[conflict["id"]] = remaining

        # Facts from other sources that merely quote this document lose the
        # quote but keep their value and provenance (see delete_source).
        orphan_quotes = self._orphan_quoting_facts(source, purged_facts)

        with self._atomic():  # one transaction: all of it or none of it
            self._emit("source.purged", MAIN_BRANCH, {"source_id": source_id},
                       actor=actor)

            # -- live tables ---------------------------------------------
            self._delete_rows("facts", "id", purged_facts)
            self._delete_rows("conclusions", "id", affected_conclusions)
            self._delete_rows("conflicts", "id", set(dropped_conflicts))
            for conflict_id, remaining in kept_conflicts.items():
                self.conn.execute(
                    "UPDATE conflicts SET fact_ids = ? WHERE id = ?",
                    (json.dumps(remaining), conflict_id))
            if orphan_quotes:
                marks = ",".join("?" for _ in orphan_quotes)
                self.conn.execute(
                    f"UPDATE facts SET excerpt = NULL WHERE id IN ({marks})",
                    tuple(orphan_quotes))
            self.conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
            self._delete_rows("entities", "id", set(orphaned_entities))

            # -- event log rewrite (the irreversible part) ----------------
            self._rewrite_log_for_purge(
                source_id, purged_facts, affected_conclusions,
                set(dropped_conflicts), kept_conflicts, orphaned_entities,
                orphan_quotes, dead_merge_seqs)
            report = {"purged_facts": len(purged_facts),
                      "purged_conclusions": len(affected_conclusions),
                      "purged_entities": len(orphaned_entities),
                      "dropped_conflicts": len(dropped_conflicts)}
        self._reclaim_space()
        return report

    def _orphaned_entities(self, purged_facts: set) -> tuple[dict, set]:
        """Entities left with nothing outside the purged set lose their row
        - their name may itself be private.

        A MERGED-AWAY entity (Rohan -> R.Sharma) is purged too, but only
        when the merge currently in effect moved facts that are all being
        purged: then the name survives nowhere else and is purged lineage.
        If any moved fact has independent support, the row stays - the
        merge is a legitimate alias with living history. Splits reset the
        clock: only merges after the entity's last split count.

        Returns ({id: name} to purge, seqs of merge events to delete);
        deletes nothing itself. Iterates to a fixpoint so a purged drop
        also frees its survivor when that was the survivor's only tie.
        """
        merges = [(e["seq"], e["payload"]) for e in self.events("entities.merged")]
        splits = [(e["seq"], e["payload"]) for e in self.events("entities.split")]
        orphaned: dict = {}
        dead_merge_seqs: set = set()
        changed = True
        while changed:
            changed = False
            for entity in self._rows("SELECT * FROM entities"):
                eid = entity["id"]
                if eid in orphaned:
                    continue
                surviving_facts = [r["id"] for r in self._rows(
                    "SELECT id FROM facts WHERE entity_id = ?", (eid,))
                    if r["id"] not in purged_facts]
                if surviving_facts:
                    continue
                if entity["merged_into"]:
                    last_split = max(
                        (s for s, p in splits if p.get("drop_id") == eid),
                        default=-1)
                    effective = [(s, p) for s, p in merges
                                 if p.get("drop_id") == eid and s > last_split]
                    if not effective:
                        continue
                    seq, payload = effective[-1]
                    moved = payload.get("affected_fact_ids", [])
                    # An alias that moved NOTHING is independent lineage
                    # (scoped limitation: kept, documented) - only a merge
                    # whose every moved fact is purged makes the name
                    # purged lineage.
                    if moved and all(f in purged_facts for f in moved):
                        orphaned[eid] = entity["name"]
                        dead_merge_seqs.add(seq)
                        changed = True
                    continue
                referenced = self._one_row(
                    "SELECT id FROM entities WHERE merged_into = ? LIMIT 1",
                    (eid,))
                if referenced and referenced["id"] not in orphaned:
                    continue
                orphaned[eid] = entity["name"]
                changed = True
        return orphaned, dead_merge_seqs

    def _on_source_purged(self, branch, p, ts, cascade):
        pass  # audit marker; the rewrite below does the work

    def _conclusions_resting_on(self, fact_ids: set) -> set:
        """Transitive closure: conclusions depending on these facts, plus
        conclusions depending on those conclusions."""
        affected: set = set()
        changed = True
        while changed:
            changed = False
            for row in self._rows("SELECT id, supports FROM conclusions"):
                if row["id"] in affected:
                    continue
                supports = {s["id"] for s in json.loads(row["supports"])}
                if supports & (fact_ids | affected):
                    affected.add(row["id"])
                    changed = True
        return affected

    def _delete_rows(self, table: str, column: str, ids: set) -> None:
        if ids:
            marks = ",".join("?" for _ in ids)
            self.conn.execute(f"DELETE FROM {table} WHERE {column} IN ({marks})",
                              tuple(ids))

    def _rewrite_log_for_purge(self, source_id, purged_facts,
                               affected_conclusions, dropped_conflicts,
                               kept_conflicts, purged_entities, orphan_quotes,
                               dead_merge_seqs=()):
        """Remove or scrub log entries so replay reaches the same state
        without ever seeing the private data.

        Provenance-aware only: deletions and scrubs key on ids (source, fact,
        conclusion, conflict, entity) or on structured support lists, never
        on raw content or entity-name replacement - an unrelated source or
        entity whose text merely CONTAINS the same words survives untouched,
        and replay stays snapshot-equal.
        """
        tainted_ids = set(purged_facts) | set(affected_conclusions)
        deleted_births = set()  # surviving conclusions whose birth event died

        def conclusion_event_tainted(payload):
            """A conclusion event is purged lineage if it belongs to an
            affected conclusion OR was computed from purged facts/conclusions
            (its supports say so - the value it records is derived data)."""
            if payload.get("conclusion_id") in affected_conclusions:
                return True
            supports = {s.get("id") for s in payload.get("supports", [])}
            return bool(supports & tainted_ids)

        for event in self._rows("SELECT seq, type, payload FROM events ORDER BY seq"):
            payload = json.loads(event["payload"])
            delete = (
                (event["type"] == "source.added"
                 and payload.get("source_id") == source_id)
                or (event["type"] == "source.deleted"
                    and payload.get("source_id") == source_id)
                or (event["type"] == "fact.asserted"
                    and payload.get("fact_id") in purged_facts)
                or (event["type"] == "fact.corrected"
                    and payload.get("new_fact_id") in purged_facts)
                or (event["type"] == "fact.retracted"
                    and payload.get("fact_id") in purged_facts)
                or (event["type"].startswith("conflict.")
                    and payload.get("conflict_id") in dropped_conflicts)
                or (event["type"] == "entity.added"
                    and payload.get("entity_id") in purged_entities)
                or (event["type"] == "entities.merged"
                    and event["seq"] in dead_merge_seqs)
                or (event["type"].startswith("conclusion.")
                    and conclusion_event_tainted(payload))
            )
            if delete:
                if (event["type"] == "conclusion.derived"
                        and payload.get("conclusion_id")
                        not in affected_conclusions):
                    deleted_births.add(payload["conclusion_id"])
                self.conn.execute("DELETE FROM events WHERE seq = ?",
                                  (event["seq"],))
                continue
            # in-place scrubs for surviving events
            changed = False
            if event["type"].startswith("conflict.") and "fact_ids" in payload:
                kept = [f for f in payload["fact_ids"] if f not in purged_facts]
                if kept != payload["fact_ids"]:
                    payload["fact_ids"] = kept
                    changed = True
            if event["type"] in ("entities.merged", "entities.split"):
                kept = [f for f in payload.get("affected_fact_ids", [])
                        if f not in purged_facts]
                if kept != payload.get("affected_fact_ids"):
                    payload["affected_fact_ids"] = kept
                    changed = True
            owner = payload.get("fact_id") or payload.get("new_fact_id")
            if owner in orphan_quotes and payload.get("excerpt") is not None:
                payload["excerpt"] = None
                changed = True
            if changed:
                self.conn.execute("UPDATE events SET payload = ? WHERE seq = ?",
                                  (json.dumps(payload), event["seq"]))
        # A surviving conclusion whose birth event was purged is reborn at
        # its earliest surviving state - on replay that event creates the
        # row, so align the live row's computed_at with it.
        for conclusion_id in deleted_births:
            row = self._one_row(
                "SELECT MIN(recorded_at) AS t FROM events"
                " WHERE type LIKE 'conclusion.%'"
                " AND json_extract(payload, '$.conclusion_id') = ?",
                (conclusion_id,))
            if row and row["t"]:
                self.conn.execute(
                    "UPDATE conclusions SET computed_at = ? WHERE id = ?",
                    (row["t"], conclusion_id))

    def _orphan_quoting_facts(self, source: dict, owned: set) -> set:
        """Facts from OTHER sources whose excerpt quotes the deleted source's
        text, without their own source also containing it - i.e. the quote
        can only have come from the dead document. A fact whose own source
        contains the same text is legitimately evidenced and keeps its
        excerpt (duplicate-content sources stay independent)."""
        content = source["content"]
        if not content:
            return set()
        orphans = set()
        for row in self._rows(
                "SELECT id, source_id, excerpt FROM facts"
                " WHERE excerpt IS NOT NULL AND source_id IS NOT ?",
                (source["id"],)):
            excerpt = row["excerpt"]
            if excerpt not in content:
                continue
            if row["id"] in owned:
                continue
            own = self.get_source(row["source_id"]) if row["source_id"] else None
            if own is not None and own["content"] and excerpt in own["content"]:
                continue  # the quote is backed by its own source
            orphans.add(row["id"])
        return orphans

    def _scrub_source_content(self, source: dict, fact_ids: list[str]) -> None:
        """Remove the source's private text from facts and the event log.

        Provenance-aware only: scrubbing keys on source_id / the owning fact
        - never on raw string replacement - so an unrelated source that
        happens to hold identical content keeps it, and replay stays
        snapshot-equal. Facts from other sources that merely QUOTE the dead
        document lose the quote (they cannot be quoting anywhere else), but
        keep their value and their own provenance.
        """
        fact_ids = set(fact_ids)
        orphans = self._orphan_quoting_facts(source, fact_ids)
        scrub_ids = fact_ids | orphans
        if scrub_ids:
            marks = ",".join("?" for _ in scrub_ids)
            self.conn.execute(
                f"UPDATE facts SET excerpt = NULL WHERE id IN ({marks})",
                tuple(scrub_ids))
        title = source["title"]
        for event in self._rows("SELECT seq, payload FROM events"):
            payload = json.loads(event["payload"])
            # Only the fact that OWNS this payload's excerpt decides whether
            # it gets scrubbed: a correction event mentions the old fact id
            # but its excerpt belongs to the new fact (possibly new evidence).
            owner = payload.get("fact_id") or payload.get("new_fact_id")
            touched = (payload.get("source_id") == source["id"]
                       or owner in scrub_ids)
            changed = False
            if touched:
                for key in ("content", "excerpt"):
                    if payload.get(key) is not None:
                        payload[key] = None
                        changed = True
                if (payload.get("title") == title
                        and payload.get("source_id") == source["id"]):
                    payload["title"] = "[deleted]"
                    changed = True
            if changed:
                self.conn.execute("UPDATE events SET payload = ? WHERE seq = ?",
                                  (json.dumps(payload), event["seq"]))

    # ------------------------------------------------------------------
    # entities
    # ------------------------------------------------------------------

    def add_entity(self, name: str) -> str:
        """Return the id of the entity called ``name``, creating it on first use.

                Names are stripped of surrounding whitespace; blank names are
                rejected. The same name always resolves to the same entity.
        """
        name = name.strip()
        if not name:
            raise MemoryLibError("entity name must not be empty")
        existing = self._one_row("SELECT * FROM entities WHERE name = ?", (name,))
        if existing:
            return existing["id"]
        entity_id = self._new_id("ent")
        self._emit("entity.added", MAIN_BRANCH,
                   {"entity_id": entity_id, "name": name})
        return entity_id

    def _on_entity_added(self, branch, p, ts, cascade):
        self.conn.execute(
            "INSERT OR IGNORE INTO entities(id, name, recorded_at) VALUES (?,?,?)",
            (p["entity_id"], p["name"], ts))

    def get_entity(self, entity_id: str) -> dict | None:
        """Return one entity by id, or None when it does not exist.
        """
        return self._one_row("SELECT * FROM entities WHERE id = ?", (entity_id,))

    def entities(self) -> list[dict]:
        """Return every known entity.
        """
        return self._rows("SELECT * FROM entities ORDER BY recorded_at")

    def resolve_entity(self, ref: str | None) -> str | None:
        """Resolve a name or id to the surviving entity id (follows merges)."""
        if ref is None:
            return None
        row = self._one_row("SELECT * FROM entities WHERE id = ? OR name = ?",
                            (ref, ref))
        if row is None:
            return None
        seen = set()
        while row["merged_into"]:
            if row["id"] in seen:  # defensive: merge cycles must not hang
                break
            seen.add(row["id"])
            row = self.get_entity(row["merged_into"])
            if row is None:
                return None
        return row["id"]

    def merge_entities(self, keep: str, drop: str) -> dict:
        """Treat two entities as one; every fact pointing at ``drop`` moves."""
        keep_id = self.resolve_entity(keep)
        drop_id = self.resolve_entity(drop)
        if not keep_id or not drop_id:
            raise NotFound(f"entity {keep!r} or {drop!r}")
        if keep_id == drop_id:
            raise MemoryLibError("cannot merge an entity into itself")
        affected = [r["id"] for r in self._rows(
            "SELECT id FROM facts WHERE entity_id = ?", (drop_id,))]
        self._emit("entities.merged", MAIN_BRANCH,
                   {"keep_id": keep_id, "drop_id": drop_id,
                    "affected_fact_ids": affected})
        return {"keep_id": keep_id, "drop_id": drop_id, "moved_facts": len(affected)}

    def _on_entities_merged(self, branch, p, ts, cascade):
        self.conn.execute("UPDATE facts SET entity_id = ? WHERE entity_id = ?",
                          (p["keep_id"], p["drop_id"]))
        self.conn.execute("UPDATE entities SET merged_into = ? WHERE id = ?",
                          (p["keep_id"], p["drop_id"]))
        if cascade:
            for fact_branch in self._branches_of(p["affected_fact_ids"]):
                self._refresh_conflicts(fact_branch)
                self._facts_changed(fact_branch, set(p["affected_fact_ids"]))

    def split_entity(self, keep: str, drop: str) -> dict:
        """Undo an entity merge: restore exactly the facts that were moved.

        Splits must happen in the reverse order of merges. If the keep
        entity has itself been merged into a third entity, splitting an
        inner merge now would move facts out from under the outer one and
        misattribute them - so it is rejected, naming the merge to undo
        first.
        """
        keep_row = self._one_row("SELECT * FROM entities WHERE id = ? OR name = ?",
                                 (keep, keep))
        drop_row = self._one_row("SELECT * FROM entities WHERE id = ? OR name = ?",
                                 (drop, drop))
        if keep_row is None or drop_row is None:
            raise NotFound(f"entity {keep!r} or {drop!r}")
        if keep_row["merged_into"]:
            outer = self.get_entity(keep_row["merged_into"])
            outer_name = outer["name"] if outer else keep_row["merged_into"]
            raise MemoryLibError(
                f"{keep_row['name']!r} is itself merged into {outer_name!r}; "
                "split the outer merge first (undo merges in reverse order)")
        keep_id = keep_row["id"]
        drop_id = drop_row["id"]
        merge_event = self._latest_event("entities.merged",
                                         lambda p: p.get("drop_id") == drop_id)
        if merge_event is None:
            raise NotFound(f"no merge involving entity {drop_id} to undo")
        affected = merge_event["affected_fact_ids"]
        self._emit("entities.split", MAIN_BRANCH,
                   {"keep_id": keep_id, "drop_id": drop_id,
                    "affected_fact_ids": affected})
        return {"keep_id": keep_id, "drop_id": drop_id, "restored_facts": len(affected)}

    def _on_entities_split(self, branch, p, ts, cascade):
        if p["affected_fact_ids"]:
            marks = ",".join("?" for _ in p["affected_fact_ids"])
            self.conn.execute(
                f"UPDATE facts SET entity_id = ? WHERE id IN ({marks})",
                (p["drop_id"], *p["affected_fact_ids"]))
        self.conn.execute("UPDATE entities SET merged_into = NULL WHERE id = ?",
                          (p["drop_id"],))
        if cascade:
            for fact_branch in self._branches_of(p["affected_fact_ids"]):
                self._refresh_conflicts(fact_branch)
                self._facts_changed(fact_branch, set(p["affected_fact_ids"]))

    def _branches_of(self, fact_ids) -> set[str]:
        if not fact_ids:
            return set()
        marks = ",".join("?" for _ in fact_ids)
        return {r["branch"] for r in self._rows(
            f"SELECT DISTINCT branch FROM facts WHERE id IN ({marks})", tuple(fact_ids))}

    def _latest_event(self, type_: str, match) -> dict | None:
        for event in reversed(self.events(type_)):
            if match(event["payload"]):
                return event["payload"]
        return None

    # ------------------------------------------------------------------
    # facts (bitemporal)
    # ------------------------------------------------------------------

    def assert_fact(self, entity: str, predicate: str, value,
                    valid_from: str, valid_to: str | None = None,
                    source_id: str | None = None, excerpt: str | None = None,
                    branch: str = MAIN_BRANCH, actor: str = "system") -> str:
        """Record a new fact. Values are stored as JSON.

        Evidence is verified at the door: a cited source must exist (and not
        be deleted), and an excerpt must be a verbatim span of that source's
        content. An excerpt without a source is an unverifiable quote and is
        rejected. Note this checks text presence, not that the source
        actually supports the claim - entailment stays a human boundary.
        """
        start, end = self._validate_window(valid_from, valid_to)
        self._validate_value(value)
        self._validate_evidence(source_id, excerpt)
        entity_id = self.resolve_entity(entity)
        if entity_id is None:
            entity_id = self.add_entity(entity)
        fact_id = self._new_id("f")
        self._emit("fact.asserted", branch, {
            "fact_id": fact_id, "entity_id": entity_id, "predicate": predicate,
            "value": value, "valid_from": start,
            "valid_to": end,
            "source_id": source_id, "excerpt": excerpt, "branched_from": None,
        }, actor=actor)
        return fact_id

    def _validate_evidence(self, source_id: str | None,
                           excerpt: str | None) -> None:
        if source_id is not None:
            source = self.get_source(source_id)
            if source is None:
                raise NotFound(f"source {source_id}")
            if source["deleted"]:
                raise MemoryLibError(
                    f"source {source_id} is deleted; it cannot back new facts")
            if excerpt is not None and (
                    source["content"] is None
                    or excerpt not in source["content"]):
                raise MemoryLibError(
                    "excerpt must be a verbatim span of the source's content")
        elif excerpt is not None:
            raise MemoryLibError(
                "excerpt requires a source_id - an unverifiable quote is not evidence")

    @staticmethod
    def _validate_window(valid_from: str, valid_to: str | None):
        """Normalize and check the valid-time window, or raise clearly."""
        try:
            start = normalize_ts(valid_from)
            end = normalize_ts(valid_to) if valid_to else None
        except ValueError as exc:
            raise MemoryLibError(f"invalid timestamp: {exc}") from exc
        if end is not None and end <= start:
            raise MemoryLibError(
                f"valid_to ({valid_to}) must be after valid_from ({valid_from})")
        return start, end

    @staticmethod
    def _validate_value(value) -> None:
        try:
            json.dumps(value)
        except (TypeError, ValueError) as exc:
            raise MemoryLibError(f"value must be JSON-serializable: {exc}") from exc

    @staticmethod
    def _windows_overlap(a: dict, b: dict) -> bool:
        """Half-open valid-time windows [valid_from, valid_to or infinity)."""
        a_end = a["valid_to"] or "9999-12-31T23:59:59"
        b_end = b["valid_to"] or "9999-12-31T23:59:59"
        return a["valid_from"] < b_end and b["valid_from"] < a_end

    def _disagreeing(self, rows: list[dict]) -> set:
        """Ids of facts that genuinely conflict: different values with
        overlapping valid windows. Facts valid in disjoint periods are a
        timeline, not a disagreement."""
        bad = set()
        for i, a in enumerate(rows):
            for b in rows[i + 1:]:
                if a["value"] != b["value"] and self._windows_overlap(a, b):
                    bad.add(a["id"])
                    bad.add(b["id"])
        return bad

    def _on_fact_asserted(self, branch, p, ts, cascade):
        self.conn.execute(
            "INSERT INTO facts(id, branch, entity_id, predicate, value, valid_from,"
            " valid_to, source_id, excerpt, branched_from, status, recorded_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,'active',?)",
            (p["fact_id"], branch, p["entity_id"], p["predicate"],
             json.dumps(p["value"]), p["valid_from"], p["valid_to"],
             p.get("source_id"), p.get("excerpt"), p.get("branched_from"), ts))
        if cascade:
            self._refresh_conflicts(branch, (p["entity_id"], p["predicate"]))
            self._revive_stalled_conclusions(branch)

    def correct_fact(self, fact_id: str, value=_UNSET,
                     valid_from: str | None = None, valid_to: str | None = None,
                     source_id: str | None = None, excerpt: str | None = None,
                     actor: str = "system") -> str:
        """Record-time correction: the old version is closed, a new one opens.

        Both versions stay in the log, so "what did we know on Tuesday?"
        keeps answering truthfully. Pass ``value=None`` to set the value to
        JSON null explicitly; omit ``value`` to leave it unchanged. When the
        value itself changes, the old source/excerpt are NOT inherited - a
        changed claim needs its own evidence, otherwise proofs would quote
        text that says something else. New evidence is verified the same way
        as in assert_fact.
        """
        old = self.get_fact(fact_id)
        if old is None or old["superseded_at"] is not None:
            raise NotFound(f"active fact {fact_id}")
        value_changed = value is not _UNSET
        if value_changed:
            self._validate_value(value)
        new_source = source_id if (source_id or value_changed) else old["source_id"]
        new_excerpt = excerpt if (excerpt or value_changed) else old["excerpt"]
        if value_changed or source_id or excerpt:
            self._validate_evidence(new_source, new_excerpt)
        new_from, new_to = self._validate_window(
            valid_from if valid_from else old["valid_from"],
            valid_to if valid_to else old["valid_to"])
        new_id = self._new_id("f")
        self._emit("fact.corrected", old["branch"], {
            "old_fact_id": fact_id, "new_fact_id": new_id,
            "entity_id": old["entity_id"], "predicate": old["predicate"],
            "value": value if value_changed else json.loads(old["value"]),
            "valid_from": new_from,
            "valid_to": new_to,
            "source_id": new_source,
            "excerpt": new_excerpt,
            "branched_from": old["branched_from"] or old["id"],
        }, actor=actor)
        return new_id

    def _on_fact_corrected(self, branch, p, ts, cascade):
        self.conn.execute(
            "UPDATE facts SET superseded_at = ? WHERE id = ?", (ts, p["old_fact_id"]))
        self.conn.execute(
            "INSERT INTO facts(id, branch, entity_id, predicate, value, valid_from,"
            " valid_to, source_id, excerpt, branched_from, status, recorded_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,'active',?)",
            (p["new_fact_id"], branch, p["entity_id"], p["predicate"],
             json.dumps(p["value"]), p["valid_from"], p["valid_to"],
             p.get("source_id"), p.get("excerpt"), p.get("branched_from"), ts))
        if cascade:
            self._refresh_conflicts(branch, (p["entity_id"], p["predicate"]))
            self._facts_changed(branch, {p["old_fact_id"], p["new_fact_id"]})

    def retract_fact(self, fact_id: str, reason: str = "retracted",
                     actor: str = "system") -> None:
        """Mark a fact as no longer claimed (it was never true, or stopped
                being true). The fact stays in history; it just stops counting as
                active evidence, and dependent conclusions are recomputed.
        """
        fact = self.get_fact(fact_id)
        if fact is None or fact["superseded_at"] is not None:
            raise NotFound(f"active fact {fact_id}")
        self._emit("fact.retracted", fact["branch"],
                   {"fact_id": fact_id, "reason": reason}, actor=actor)

    def _on_fact_retracted(self, branch, p, ts, cascade):
        self.conn.execute(
            "UPDATE facts SET status = 'retracted', retract_reason = ?,"
            " superseded_at = ? WHERE id = ?",
            (p.get("reason", "retracted"), ts, p["fact_id"]))
        if cascade:
            fact = self._one_row(
                "SELECT entity_id, predicate FROM facts WHERE id = ?",
                (p["fact_id"],))
            pair = (fact["entity_id"], fact["predicate"]) if fact else None
            self._refresh_conflicts(branch, pair)
            self._facts_changed(branch, {p["fact_id"]})

    def get_fact(self, fact_id: str) -> dict | None:
        """Return one fact by id, or None when it does not exist.
        """
        return self._one_row("SELECT * FROM facts WHERE id = ?", (fact_id,))

    def current_facts(self, branch: str = MAIN_BRANCH, entity_id: str | None = None,
                      predicate: str | None = None, valid_at: str | None = None,
                      window_from: str | None = None,
                      window_to: str | None = None) -> list[dict]:
        """Active, non-superseded facts as known *now*.

        ``valid_at`` keeps facts valid at one instant; ``window_from`` /
        ``window_to`` keep facts whose valid period overlaps the query
        window at all - the shape "any conflicts during March?" needs.
        """
        sql = ("SELECT * FROM facts WHERE branch = ? AND status = 'active'"
               " AND superseded_at IS NULL")
        args: list = [branch]
        if entity_id:
            sql += " AND entity_id = ?"
            args.append(entity_id)
        if predicate:
            sql += " AND predicate = ?"
            args.append(predicate)
        if valid_at:
            ts = normalize_ts(valid_at)
            sql += " AND valid_from <= ? AND (valid_to IS NULL OR valid_to > ?)"
            args += [ts, ts]
        if window_from or window_to:
            start = normalize_ts(window_from) if window_from else "0001-01-01T00:00:00"
            end = normalize_ts(window_to) if window_to else "9999-12-31T23:59:59"
            sql += " AND valid_from < ? AND (valid_to IS NULL OR valid_to > ?)"
            args += [end, start]
        return self._rows(sql + " ORDER BY valid_from, id", tuple(args))

    def knowledge_at(self, recorded: str, valid_at: str | None = None,
                     entity: str | None = None, predicate: str | None = None,
                     branch: str = MAIN_BRANCH) -> list[dict]:
        """What the system knew at a past moment (recorded-time travel).

        Every returned fact was current belief at that moment: the filter
        keeps facts the system had learned by then and had not yet lost.
        """
        t = normalize_ts(recorded)
        sql = ("SELECT * FROM facts WHERE branch = ? AND recorded_at <= ?"
               " AND (superseded_at IS NULL OR superseded_at > ?)")
        args: list = [branch, t, t]
        entity_id = self.resolve_entity(entity) if entity else None
        if entity_id:
            sql += " AND entity_id = ?"
            args.append(entity_id)
        if predicate:
            sql += " AND predicate = ?"
            args.append(predicate)
        if valid_at:
            v = normalize_ts(valid_at)
            sql += " AND valid_from <= ? AND (valid_to IS NULL OR valid_to > ?)"
            args += [v, v]
        rows = self._rows(sql + " ORDER BY recorded_at, id", tuple(args))
        for row in rows:
            row["value"] = json.loads(row["value"])
            row["known_active"] = True
        return rows

    def fact_history(self, entity: str, predicate: str,
                     branch: str = MAIN_BRANCH) -> list[dict]:
        """Every recorded version of (entity, predicate), oldest first.

        Each row gets ``current``: True only on the version believed now.
        """
        entity_id = self.resolve_entity(entity)
        if entity_id is None:
            return []
        rows = self._rows(
            "SELECT * FROM facts WHERE branch = ? AND entity_id = ?"
            " AND predicate = ? ORDER BY recorded_at, id",
            (branch, entity_id, predicate))
        for row in rows:
            row["value"] = json.loads(row["value"])
            row["current"] = row["superseded_at"] is None and row["status"] == "active"
        return rows

    def value_of(self, entity: str, predicate: str, branch: str = MAIN_BRANCH,
                 valid_at: str | None = None, window_from: str | None = None,
                 window_to: str | None = None) -> dict:
        """Answer a single-valued question.

        Returns a value, a conflict (with both candidates and sources), or
        unknown. Disagreement is reported, never silently averaged or picked.
        With ``window_from``/``window_to`` the question becomes "what held
        any time during this window?" - facts overlapping the window are
        considered and conflicting ones reported as such.
        """
        entity_id = self.resolve_entity(entity)
        if entity_id is None:
            return {"status": "unknown", "reason": f"no entity {entity!r}"}
        rows = self.current_facts(branch, entity_id=entity_id,
                                  predicate=predicate, valid_at=valid_at,
                                  window_from=window_from, window_to=window_to)
        if not rows:
            return {"status": "unknown", "reason": "no active facts"}
        by_value: dict[str, list[dict]] = {}
        for row in rows:
            by_value.setdefault(row["value"], []).append(row)
        if len(by_value) > 1:
            bad = self._disagreeing(rows)
            if len(bad) < 2:
                # Disagreement, but in disjoint valid periods: a timeline,
                # not a conflict. The latest-starting window is the answer.
                row = max(rows, key=lambda r: r["valid_from"])
                return {"status": "value", "value": json.loads(row["value"]),
                        "fact_id": row["id"],
                        "note": "earlier values apply to disjoint periods"}
            candidates = []
            for row in rows:
                if row["id"] not in bad:
                    continue
                source = self.get_source(row["source_id"]) if row["source_id"] else None
                candidates.append({
                    "fact_id": row["id"], "value": json.loads(row["value"]),
                    "source": source["title"] if source else None,
                    "excerpt": row["excerpt"],
                })
            return {"status": "conflict", "candidates": candidates}
        row = rows[0]
        return {"status": "value", "value": json.loads(row["value"]),
                "fact_id": row["id"]}

    # ------------------------------------------------------------------
    # conflicts
    # ------------------------------------------------------------------

    def _refresh_conflicts(self, branch: str, pair: tuple | None = None) -> None:
        """Keep one open conflict per disagreeing (entity, predicate) pair.

        Called after every fact change. Conflicts appear when active facts
        disagree and auto-resolve when they stop disagreeing (correction,
        retraction, resolution) - but never by silently picking a value.

        ``pair`` scopes the scan: a single-fact change (assert, correction,
        retraction) can only alter the disagreement state of that fact's own
        (entity_id, predicate) pair - every other pair's active fact set is
        untouched - so only it and the pairs with open conflicts need
        re-examination. Bulk operations that move many facts at once (source
        deletion, entity merge/split) pass each affected pair or None for a
        full scan. The emitted events are identical either way; the scoped
        scan is what keeps ingest linear as the store grows.
        """
        open_conflicts = { (c["entity_id"], c["predicate"]): c for c in
            self._rows("SELECT * FROM conflicts WHERE branch = ? AND status = 'open'",
                       (branch,))}
        if pair is None:
            key_pairs = [(k["entity_id"], k["predicate"]) for k in self._rows(
                "SELECT DISTINCT entity_id, predicate FROM facts"
                " WHERE branch = ? AND status = 'active' AND superseded_at IS NULL",
                (branch,))]
        else:
            key_pairs = [pair]
        examined: set = set()
        for entity_id, predicate in key_pairs:
            if (entity_id, predicate) in examined:
                continue
            examined.add((entity_id, predicate))
            self._sync_conflict(branch, entity_id, predicate,
                                open_conflicts.get((entity_id, predicate)))
        for (entity_id, predicate), conflict in open_conflicts.items():
            if (entity_id, predicate) in examined:
                continue
            self._sync_conflict(branch, entity_id, predicate, conflict)

    def _sync_conflict(self, branch: str, entity_id: str, predicate: str,
                       existing: dict | None) -> None:
        """Create, update or auto-resolve the conflict record for one pair."""
        rows = self.current_facts(branch, entity_id=entity_id,
                                  predicate=predicate)
        bad = self._disagreeing(rows)
        if len(bad) >= 2:
            fact_ids = sorted(bad)
            if existing is None:
                self._emit("conflict.created", branch, {
                    "conflict_id": self._new_id("cf"), "entity_id": entity_id,
                    "predicate": predicate, "fact_ids": fact_ids})
            elif sorted(json.loads(existing["fact_ids"])) != fact_ids:
                self._emit("conflict.updated", branch,
                           {"conflict_id": existing["id"], "fact_ids": fact_ids})
        elif existing is not None:
            self._emit("conflict.resolved", branch,
                       {"conflict_id": existing["id"], "keep_fact_id": None,
                        "resolution": "auto"})

    def _on_conflict_created(self, branch, p, ts, cascade):
        self.conn.execute(
            "INSERT OR REPLACE INTO conflicts(id, branch, entity_id, predicate,"
            " fact_ids, status, created_at) VALUES (?,?,?,?,?,'open',?)",
            (p["conflict_id"], branch, p["entity_id"], p["predicate"],
             json.dumps(p["fact_ids"]), ts))
        if cascade:
            # Conclusions resting on a now-contested fact must not keep
            # presenting a settled answer.
            self._facts_changed(branch, set(p["fact_ids"]))

    def _on_conflict_updated(self, branch, p, ts, cascade):
        self.conn.execute("UPDATE conflicts SET fact_ids = ? WHERE id = ?",
                          (json.dumps(p["fact_ids"]), p["conflict_id"]))
        if cascade:
            self._facts_changed(branch, set(p["fact_ids"]))

    def _on_conflict_resolved(self, branch, p, ts, cascade):
        self.conn.execute(
            "UPDATE conflicts SET status = 'resolved', resolution = ?,"
            " resolved_at = ? WHERE id = ?",
            (p.get("resolution") or p.get("keep_fact_id"), ts, p["conflict_id"]))

    def conflicts(self, branch: str = MAIN_BRANCH, open_only: bool = False) -> list[dict]:
        """Return recorded conflicts on a branch; ``open_only`` skips resolved ones.
        """
        sql = "SELECT * FROM conflicts WHERE branch = ?"
        if open_only:
            sql += " AND status = 'open'"
        rows = self._rows(sql + " ORDER BY created_at", (branch,))
        for row in rows:
            row["fact_ids"] = json.loads(row["fact_ids"])
        return rows

    def resolve_conflict(self, conflict_id: str, keep_fact_id: str) -> None:
        """Human decision: keep one fact, retract its actual competitors.

        Only facts that genuinely disagree with the kept one - different
        value AND overlapping valid window - are retracted. A fact linked
        to the conflict only through a disjoint window is innocent and
        stays active.
        """
        conflict = self._one_row("SELECT * FROM conflicts WHERE id = ?",
                                 (conflict_id,))
        if conflict is None or conflict["status"] != "open":
            raise NotFound(f"open conflict {conflict_id}")
        fact_ids = json.loads(conflict["fact_ids"])
        if keep_fact_id not in fact_ids:
            raise MemoryLibError(f"{keep_fact_id} is not part of {conflict_id}")
        keep = self.get_fact(keep_fact_id)
        if keep is None:
            raise NotFound(f"fact {keep_fact_id}")
        for fact_id in fact_ids:
            if fact_id == keep_fact_id:
                continue
            fact = self.get_fact(fact_id)
            if (fact and fact["superseded_at"] is None
                    and fact["value"] != keep["value"]
                    and self._windows_overlap(fact, keep)):
                self._emit("fact.retracted", conflict["branch"],
                           {"fact_id": fact_id, "reason": "conflict_resolved"})
        self._emit("conflict.resolved", conflict["branch"],
                   {"conflict_id": conflict_id, "keep_fact_id": keep_fact_id,
                    "resolution": "manual"})

    # ------------------------------------------------------------------
    # derivation rules + dependency engine
    # ------------------------------------------------------------------

    def register_rule(self, name: str, fn) -> None:
        """Register a derivation rule: ``fn(view, params) -> value``."""
        self.rules[name] = fn

    def derive(self, rule: str, params: dict, branch: str = MAIN_BRANCH) -> dict:
        """Compute a conclusion and remember exactly what it rests on.

        One question, one conclusion: deriving with a rule and params a
        conclusion already answers on this branch (list order in params
        ignored) returns THAT conclusion, recomputed against current
        facts, instead of forking a duplicate that would recompute in
        lockstep forever. A genuinely different question - different
        rule, entity set or predicate - gets its own conclusion.
        """
        if rule not in self.rules:
            raise NotFound(f"rule {rule}")
        existing = self._find_conclusion(branch, rule, params)
        if existing is not None:
            self._recompute_conclusion(existing["id"])
            return self.get_conclusion(existing["id"])
        conclusion_id = self._new_id("c")
        payload = self._run_rule(conclusion_id, rule, params, branch)
        payload["params"] = params
        self._emit("conclusion.derived", branch, payload)
        return self.get_conclusion(conclusion_id)

    @staticmethod
    def _canon_params(value):
        """Order-insensitive normal form for param comparison only."""
        if isinstance(value, dict):
            return {k: MemoryLibrary._canon_params(v)
                    for k, v in sorted(value.items())}
        if isinstance(value, list):
            return sorted((MemoryLibrary._canon_params(v) for v in value),
                          key=repr)
        return value

    def _find_conclusion(self, branch: str, rule: str,
                         params: dict) -> dict | None:
        """The existing conclusion answering this exact question, if any."""
        target = json.dumps(self._canon_params(params), sort_keys=True)
        for row in self._rows(
                "SELECT * FROM conclusions WHERE branch = ? AND rule = ?",
                (branch, rule)):
            self._decode_conclusion(row)
            if json.dumps(self._canon_params(row["params"]),
                          sort_keys=True) == target:
                return row
        return None

    def _run_rule(self, conclusion_id: str, rule: str, params: dict,
                  branch: str) -> dict:
        view = ReadView(self, branch)
        try:
            value = self.rules[rule](view, params)
            return {"conclusion_id": conclusion_id, "rule": rule,
                    "params": params, "status": VALID, "value": value,
                    "reason": None, "supports": view.touched}
        except InsufficientEvidence as exc:
            return {"conclusion_id": conclusion_id, "rule": rule,
                    "params": params, "status": INVALID, "value": None,
                    "reason": str(exc), "supports": view.touched}
        except ConflictedValue as exc:
            return {"conclusion_id": conclusion_id, "rule": rule,
                    "params": params, "status": CONFLICTED, "value": None,
                    "reason": str(exc), "supports": view.touched}

    def _on_conclusion_derived(self, branch, p, ts, cascade):
        self.conn.execute(
            "INSERT OR REPLACE INTO conclusions(id, branch, rule, params, status,"
            " value, reason, supports, computed_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (p["conclusion_id"], branch, p["rule"], json.dumps(p["params"]),
             p["status"], json.dumps(p["value"]) if p["status"] == VALID else None,
             p["reason"], json.dumps(p["supports"]), ts, ts))

    def _on_conclusion_rederived(self, branch, p, ts, cascade):
        cur = self.conn.execute(
            "UPDATE conclusions SET status = ?, value = ?, reason = ?, supports = ?,"
            " updated_at = ? WHERE id = ?",
            (p["status"], json.dumps(p["value"]) if p["status"] == VALID else None,
             p["reason"], json.dumps(p["supports"]), ts, p["conclusion_id"]))
        if cur.rowcount == 0:
            # Replay after a purge removed this conclusion's birth event:
            # the earliest surviving state creates the row.
            self._on_conclusion_derived(branch, p, ts, cascade)

    def get_conclusion(self, conclusion_id: str) -> dict | None:
        """Return one conclusion by id, or None when it does not exist.
        """
        row = self._one_row("SELECT * FROM conclusions WHERE id = ?",
                            (conclusion_id,))
        if row is not None:
            self._decode_conclusion(row)
        return row

    @staticmethod
    def _decode_conclusion(row: dict) -> None:
        row["supports"] = json.loads(row["supports"])
        row["params"] = json.loads(row["params"])
        if row["value"] is not None:
            row["value"] = json.loads(row["value"])

    def conclusions(self, branch: str = MAIN_BRANCH,
                    include_closed: bool = False) -> list[dict]:
        """Return conclusions derived on a branch.

                By default only the latest, still-open state of each conclusion is
                returned; ``include_closed`` also returns superseded or retracted
                states for audit.
        """
        sql = "SELECT * FROM conclusions WHERE branch = ?"
        if not include_closed:
            sql += " AND status = 'valid'"
        rows = self._rows(sql + " ORDER BY computed_at", (branch,))
        for row in rows:
            self._decode_conclusion(row)
        return rows

    def _facts_changed(self, branch: str, fact_ids: set,
                       conclusion_ids: set = frozenset()) -> None:
        """Targeted recomputation: only conclusions resting on changed facts
        (or changed conclusions) are recomputed, cascading outward."""
        changed = set(fact_ids) | set(conclusion_ids)
        queue = deque(self._dependent_conclusions(branch, changed))
        processed: set[str] = set()
        while queue:
            conclusion_id = queue.popleft()
            if conclusion_id in processed:
                continue
            processed.add(conclusion_id)
            if self._recompute_conclusion(conclusion_id):
                queue.extend(self._dependent_conclusions(branch, {conclusion_id}))

    def _dependent_conclusions(self, branch: str, support_ids: set) -> list[str]:
        out = []
        for row in self._rows("SELECT id, supports FROM conclusions WHERE branch = ?",
                              (branch,)):
            supports = {s["id"] for s in json.loads(row["supports"])}
            if supports & support_ids:
                out.append(row["id"])
        return out

    def _recompute_conclusion(self, conclusion_id: str) -> bool:
        """Re-run a conclusion's rule; emit an event only if anything changed."""
        row = self.get_conclusion(conclusion_id)
        new = self._run_rule(conclusion_id, row["rule"], row["params"], row["branch"])
        unchanged = (new["status"] == row["status"] and new["value"] == row["value"]
                     and new["supports"] == row["supports"])
        if unchanged:
            return False
        event = ("conclusion.rederived" if new["status"] == VALID
                 else "conclusion.invalidated")
        self._emit(event, row["branch"], new)
        return True

    def _on_conclusion_invalidated(self, branch, p, ts, cascade):
        self._on_conclusion_rederived(branch, p, ts, cascade)

    def _revive_stalled_conclusions(self, branch: str) -> None:
        """A brand-new fact can repair conclusions that failed for lack of
        evidence or conflict; valid conclusions are left strictly alone."""
        stalled = self._rows(
            "SELECT id FROM conclusions WHERE branch = ? AND status != 'valid'",
            (branch,))
        for row in stalled:
            self._recompute_conclusion(row["id"])

    # ------------------------------------------------------------------
    # branches and merge
    # ------------------------------------------------------------------

    def _branch_exists(self, name: str) -> bool:
        # The main branch exists from the start, before any event names it.
        return name == MAIN_BRANCH or name in self.branches()

    def branches(self) -> list[str]:
        """Return the names of all branches that have any recorded state.
        """
        return [r["branch"] for r in self._rows(
            "SELECT DISTINCT branch FROM facts UNION"
            " SELECT branch FROM conclusions UNION"
            " SELECT branch FROM events ORDER BY 1")]

    def create_branch(self, name: str, from_branch: str = MAIN_BRANCH) -> None:
        """Fork a branch: current facts and conclusions are copied over."""
        if name in self.branches():
            raise BranchExists(name)
        if not self._branch_exists(from_branch):
            raise NotFound(f"branch {from_branch}")
        self._emit("branch.created", name,
                   {"branch": name, "from_branch": from_branch})
        for fact in self.current_facts(from_branch):
            self._emit("fact.asserted", name, {
                "fact_id": self._new_id("f"), "entity_id": fact["entity_id"],
                "predicate": fact["predicate"], "value": json.loads(fact["value"]),
                "valid_from": fact["valid_from"], "valid_to": fact["valid_to"],
                "source_id": fact["source_id"], "excerpt": fact["excerpt"],
                "branched_from": fact["branched_from"] or fact["id"],
            })
        for conclusion in self.conclusions(from_branch, include_closed=True):
            payload = self._run_rule(self._new_id("c"), conclusion["rule"],
                                     conclusion["params"], name)
            payload["params"] = conclusion["params"]
            self._emit("conclusion.derived", name, payload)

    def _on_branch_created(self, branch, p, ts, cascade):
        pass  # marker event; the copies are ordinary fact/conclusion events

    def merge_branch(self, source: str, into: str = MAIN_BRANCH) -> dict:
        """Merge a branch. Agreements are absorbed; disagreements become
        open conflicts - nothing is silently overwritten."""
        for branch in (source, into):
            if not self._branch_exists(branch):
                raise NotFound(f"branch {branch}")
        report = {"added": [], "skipped": [], "conflicts": []}
        for fact in self.current_facts(source):
            if fact["branch"] == into:
                continue
            # Match against ALL active twins, not just the first: an
            # unresolved conflict means several exist, and re-merging must
            # be idempotent rather than duplicating the incoming fact.
            twins = self._rows(
                "SELECT * FROM facts WHERE branch = ? AND entity_id = ?"
                " AND predicate = ? AND status = 'active' AND superseded_at IS NULL",
                (into, fact["entity_id"], fact["predicate"]))
            if any(twin["value"] == fact["value"] for twin in twins):
                report["skipped"].append(fact["id"])
                continue
            new_id = self._new_id("f")
            self._emit("fact.asserted", into, {
                "fact_id": new_id, "entity_id": fact["entity_id"],
                "predicate": fact["predicate"], "value": json.loads(fact["value"]),
                "valid_from": fact["valid_from"], "valid_to": fact["valid_to"],
                "source_id": fact["source_id"], "excerpt": fact["excerpt"],
                "branched_from": fact["branched_from"] or fact["id"],
            })
            if not twins:
                report["added"].append(new_id)
            else:
                report["conflicts"].append(
                    {"kept": [t["id"] for t in twins], "incoming": new_id})
        self._emit("branch.merged", into, {
            "source": source, "into": into,
            "added": len(report["added"]), "skipped": len(report["skipped"]),
            "conflicts": len(report["conflicts"])})
        return report

    def _on_branch_merged(self, branch, p, ts, cascade):
        pass  # summary event; copies were emitted as fact.asserted events

    # ------------------------------------------------------------------
    # replay and historical state
    # ------------------------------------------------------------------

    def replay(self, to_seq: int | None = None) -> "MemoryLibrary":
        """Rebuild the whole state from the event log.

        Because every mutation is an event, replaying events 1..N reproduces
        the database exactly as it was after event N. Content scrubbed by a
        privacy deletion stays gone - that is the point.
        """
        clone = MemoryLibrary(":memory:", clock=ManualClock())
        clone.rules = dict(self.rules)
        clone._replaying = True
        sql = "SELECT * FROM events"
        args: tuple = ()
        if to_seq is not None:
            sql += " WHERE seq <= ?"
            args = (to_seq,)
        for row in self._rows(sql + " ORDER BY seq", args):
            clone.conn.execute(
                "INSERT INTO events(seq, type, branch, recorded_at, actor, payload)"
                " VALUES (?,?,?,?,?,?)",
                (row["seq"], row["type"], row["branch"], row["recorded_at"],
                 row["actor"], row["payload"]))
            clone._apply(row["type"], row["branch"], json.loads(row["payload"]),
                         row["recorded_at"], cascade=False)
        clone.conn.commit()
        return clone

    def conclusion_history(self, conclusion_id: str) -> list[dict]:
        """Every state a conclusion has passed through, from the event log."""
        history = []
        for event in self.events():
            payload = event["payload"]
            if (event["type"].startswith("conclusion.")
                    and payload.get("conclusion_id") == conclusion_id):
                history.append({"at": event["recorded_at"],
                                "status": payload["status"],
                                "value": payload["value"],
                                "reason": payload["reason"]})
        return history

    def snapshot(self) -> dict:
        """Canonical dump of every table - used to verify replay fidelity."""
        snap = {}
        for table in ("events", "sources", "entities", "facts",
                      "conclusions", "conflicts"):
            snap[table] = self._rows(f"SELECT * FROM {table} ORDER BY 1")
        return snap

    # ------------------------------------------------------------------
    # lexical search
    # ------------------------------------------------------------------

    def search(self, query: str, branch: str = MAIN_BRANCH,
               limit: int = 20) -> dict:
        """Lexical search over current facts and source text.

        Plain token matching, case-insensitive: a row matches when EVERY
        query token appears verbatim in its text. No embeddings and no
        semantics - "payment" will not match "payments". A discovery
        aid over what is actually stored, not understanding.
        """
        tokens = [t.lower() for t in query.split() if t.strip()]
        if not tokens:
            return {"query": query, "facts": [], "sources": []}
        entity_names = {e["id"]: e["name"] for e in self.entities()}

        def matches(text: str) -> bool:
            hay = text.lower()
            return all(t in hay for t in tokens)

        facts = []
        for f in self.current_facts(branch):
            entity = entity_names.get(f["entity_id"], f["entity_id"])
            value = json.loads(f["value"])
            text = value if isinstance(value, str) else json.dumps(value)
            if matches(f"{entity} {f['predicate']} {text}"):
                facts.append({"fact_id": f["id"], "entity": entity,
                              "predicate": f["predicate"],
                              "value_preview": text[:200],
                              "source_id": f["source_id"]})
        sources = []
        for s in self.sources():
            if s["deleted"] or s["content"] is None:
                continue
            if matches(f"{s['title']}\n{s['content']}"):
                sources.append({"source_id": s["id"], "title": s["title"],
                                "content_preview": s["content"][:200]})
        return {"query": query, "facts": facts[:limit],
                "sources": sources[:limit]}

    # ------------------------------------------------------------------
    # proofs
    # ------------------------------------------------------------------

    def proof_fact(self, fact_id: str) -> dict:
        """Return the evidence chain behind a fact: source, excerpt, actor
                and the event that asserted it.
        """
        fact = self.get_fact(fact_id)
        if fact is None:
            raise NotFound(f"fact {fact_id}")
        fact = dict(fact)
        fact["value"] = json.loads(fact["value"])
        source = self.get_source(fact["source_id"]) if fact["source_id"] else None
        trail = [{"seq": e["seq"], "type": e["type"], "at": e["recorded_at"]}
                 for e in self.events()
                 if fact_id in (e["payload"].get("fact_id"),
                                e["payload"].get("old_fact_id"),
                                e["payload"].get("new_fact_id"))]
        return {
            "fact": fact,
            "entity": self.get_entity(fact["entity_id"]),
            "source": None if source is None else {
                "id": source["id"], "title": source["title"],
                "deleted": bool(source["deleted"]),
                "excerpt": None if source["deleted"] else fact["excerpt"],
            },
            "events": trail,
        }

    def proof(self, conclusion_id: str, _depth: int = 0,
              _seen: frozenset = frozenset()) -> dict:
        """Full proof tree for a conclusion, down to sources and events."""
        row = self.get_conclusion(conclusion_id)
        if row is None:
            raise NotFound(f"conclusion {conclusion_id}")
        node = {
            "conclusion_id": row["id"], "rule": row["rule"],
            "status": row["status"], "reason": row["reason"],
            "value": row["value"],
            "supports": [],
        }
        if _depth > 10 or conclusion_id in _seen:
            node["truncated"] = True
            return node
        for support in row["supports"]:
            if support["kind"] == "fact":
                node["supports"].append(
                    {"kind": "fact", "proof": self.proof_fact(support["id"])})
            else:
                node["supports"].append(
                    {"kind": "conclusion",
                     "proof": self.proof(support["id"], _depth + 1,
                                         _seen | {conclusion_id})})
        return node

    def render_proof(self, conclusion_id: str) -> str:
        """Human-readable proof tree, one line per step."""
        lines: list[str] = []

        def walk(node: dict, indent: str) -> None:
            if node["status"] == VALID:
                lines.append(f"{indent}= {node['value']}  (rule: {node['rule']})")
            else:
                lines.append(f"{indent}! {node['status']}: {node['reason']}")
            for support in node["supports"]:
                if support["kind"] == "fact":
                    proof = support["proof"]
                    fact = proof["fact"]
                    entity = proof["entity"]["name"] if proof["entity"] else "?"
                    lines.append(
                        f"{indent}  - {entity} . {fact['predicate']} = {fact['value']}"
                        f"  (valid from {fact['valid_from'][:10]})")
                    source = proof["source"]
                    if source is None:
                        lines.append(f"{indent}      source: none recorded")
                    elif source["deleted"]:
                        lines.append(f"{indent}      source: DELETED - no longer usable")
                    else:
                        lines.append(
                            f"{indent}      source: {source['title']}"
                            + (f'  "{source["excerpt"]}"' if source["excerpt"] else ""))
                else:
                    walk(support["proof"], indent + "  ")

        walk(self.proof(conclusion_id), "")
        return "\n".join(lines)
