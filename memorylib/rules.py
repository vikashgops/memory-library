"""Derivation rules and the read view they run against.

A rule is a plain Python function ``fn(view, params) -> value``. While it
runs, every fact or conclusion it touches through the view is recorded as a
*support*. The dependency engine uses those supports to recompute exactly
the conclusions affected by a change - never the whole world.

Rules signal trouble by raising:

* ``InsufficientEvidence`` - required facts are missing -> conclusion invalid
* ``ConflictedValue``      - facts disagree -> conclusion conflicted
"""

from __future__ import annotations

import json

from .errors import ConflictedValue, InsufficientEvidence, NotFound


class ReadView:
    """Branch-scoped, dependency-tracking view given to rule functions."""

    def __init__(self, library, branch: str):
        self._lib = library
        self.branch = branch
        self.touched: list[dict] = []

    # -- facts ---------------------------------------------------------

    def facts(self, entity: str | None = None, predicate: str | None = None,
              valid_at: str | None = None) -> list[dict]:
        """All current active facts on this branch, optionally filtered."""
        entity_id = None
        if entity is not None:
            entity_id = self._lib.resolve_entity(entity)
            if entity_id is None:
                return []  # unknown entity means no facts, not "unfiltered"
        rows = self._lib.current_facts(self.branch, entity_id=entity_id,
                                       predicate=predicate, valid_at=valid_at)
        self.touched.extend({"kind": "fact", "id": row["id"]} for row in rows)
        return rows

    def one(self, entity: str, predicate: str) -> dict:
        """Exactly one current fact for (entity, predicate).

        Raises InsufficientEvidence when there are none and ConflictedValue
        when active facts disagree - the engine never guesses a winner.
        """
        rows = self.facts(entity, predicate)
        if not rows:
            raise InsufficientEvidence(
                f"no active fact for {entity!r} / {predicate!r}")
        values = {row["value"] for row in rows}
        if len(values) > 1:
            bad = self._lib._disagreeing(rows)
            if len(bad) >= 2:
                raise ConflictedValue(
                    f"{len(values)} disagreeing facts for"
                    f" {entity!r} / {predicate!r}",
                    candidates=[r for r in rows if r["id"] in bad])
            # Disjoint valid periods: a timeline, not a conflict - the
            # latest-starting window answers.
            return max(rows, key=lambda r: r["valid_from"])
        return rows[0]

    def value(self, entity: str, predicate: str):
        """The JSON-decoded value of the single current fact."""
        return json.loads(self.one(entity, predicate)["value"])

    # -- chained conclusions -------------------------------------------

    def result_of(self, conclusion_id: str):
        """Value of another conclusion; supports are chained transitively."""
        conclusion = self._lib.get_conclusion(conclusion_id)
        if conclusion is None:
            raise NotFound(f"conclusion {conclusion_id}")
        if conclusion["status"] != "valid":
            raise InsufficientEvidence(
                f"conclusion {conclusion_id} is {conclusion['status']}")
        self.touched.append({"kind": "conclusion", "id": conclusion_id})
        return conclusion["value"]  # already JSON-decoded by get_conclusion


# -- built-in rules ------------------------------------------------------


def sum_values(view: ReadView, params: dict):
    """Sum a numeric predicate over a list of entity names/ids."""
    total = 0
    for entity in params["entities"]:
        total += view.value(entity, params["predicate"])
    return total


def avg_values(view: ReadView, params: dict):
    """Mean of a numeric predicate over a list of entity names/ids."""
    values = [view.value(entity, params["predicate"])
              for entity in params["entities"]]
    return sum(values) / len(values)


def min_value(view: ReadView, params: dict):
    """Rule helper: the smallest numeric value among the given facts.
    """
    return min(view.value(entity, params["predicate"])
               for entity in params["entities"])


def max_value(view: ReadView, params: dict):
    """Rule helper: the largest numeric value among the given facts.
    """
    return max(view.value(entity, params["predicate"])
               for entity in params["entities"])


def count_facts(view: ReadView, params: dict):
    """Count current active facts, optionally filtered by predicate."""
    return len(view.facts(predicate=params.get("predicate")))


def latest_value(view: ReadView, params: dict):
    """Mirror a single fact's value as a conclusion (useful for proofs)."""
    return view.value(params["entity"], params["predicate"])


BUILTIN_RULES = {
    "sum_values": sum_values,
    "avg_values": avg_values,
    "min_value": min_value,
    "max_value": max_value,
    "count_facts": count_facts,
    "latest_value": latest_value,
}
