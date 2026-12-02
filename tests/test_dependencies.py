"""Dependency engine: targeted recomputation and invalidation."""


def test_correction_recomputes_dependent_conclusion(budget_lib, clock):
    lib, total = budget_lib["lib"], budget_lib["total"]
    assert total["value"] == 95
    clock.advance(hours=1)
    lib.correct_fact(budget_lib["facts"]["Team Beta"], 35)
    updated = lib.get_conclusion(total["id"])
    assert updated["status"] == "valid"
    assert updated["value"] == 100


def test_only_affected_conclusions_recompute(budget_lib, clock):
    lib = budget_lib["lib"]
    # This conclusion rests on no budget fact, so a budget correction must
    # leave its row strictly untouched.
    unrelated = lib.derive("count_facts", {"predicate": "headcount"})
    stamp = lib.get_conclusion(unrelated["id"])["updated_at"]
    clock.advance(hours=1)
    lib.correct_fact(budget_lib["facts"]["Team Beta"], 35)
    assert lib.get_conclusion(unrelated["id"])["updated_at"] == stamp


def test_retraction_invalidates_conclusion(budget_lib, clock):
    lib, total = budget_lib["lib"], budget_lib["total"]
    clock.advance(hours=1)
    lib.retract_fact(budget_lib["facts"]["Team Alpha"])
    gone = lib.get_conclusion(total["id"])
    assert gone["status"] == "invalid"
    assert gone["value"] is None
    # invalid conclusions stay visible for audit, not in the default listing
    assert total["id"] not in [c["id"] for c in lib.conclusions()]
    assert total["id"] in [c["id"] for c in lib.conclusions(include_closed=True)]


def test_new_fact_can_revive_a_stalled_conclusion(lib, clock):
    total = lib.derive("sum_values", {
        "entities": ["Team Alpha", "Team Beta"], "predicate": "budget"})
    assert total["status"] == "invalid"
    clock.advance(hours=1)
    lib.assert_fact("Team Alpha", "budget", 40, "2026-03-01")
    lib.assert_fact("Team Beta", "budget", 30, "2026-03-01")
    revived = lib.get_conclusion(total["id"])
    assert revived["status"] == "valid"
    assert revived["value"] == 70


def test_chained_conclusions_cascade(lib, clock):
    def grand_total(view, params):
        return 2 * view.result_of(params["conclusion_id"])

    lib.assert_fact("Team Alpha", "budget", 40, "2026-03-01")
    lib.assert_fact("Team Beta", "budget", 30, "2026-03-01")
    half = lib.derive("sum_values", {
        "entities": ["Team Alpha", "Team Beta"], "predicate": "budget"})
    lib.register_rule("double_of", grand_total)
    double = lib.derive("double_of", {"conclusion_id": half["id"]})
    assert double["value"] == 140

    clock.advance(hours=1)
    lib.correct_fact(lib.value_of("Team Beta", "budget")["fact_id"], 50)
    assert lib.get_conclusion(half["id"])["value"] == 90
    assert lib.get_conclusion(double["id"])["value"] == 180


def test_cascade_invalidates_downstream_conclusion(lib, clock):
    def grand_total(view, params):
        return 2 * view.result_of(params["conclusion_id"])

    lib.assert_fact("Team Alpha", "budget", 40, "2026-03-01")
    lib.assert_fact("Team Beta", "budget", 30, "2026-03-01")
    half = lib.derive("sum_values", {
        "entities": ["Team Alpha", "Team Beta"], "predicate": "budget"})
    lib.register_rule("double_of", grand_total)
    double = lib.derive("double_of", {"conclusion_id": half["id"]})

    clock.advance(hours=1)
    lib.retract_fact(lib.value_of("Team Alpha", "budget")["fact_id"])
    assert lib.get_conclusion(half["id"])["status"] == "invalid"
    assert lib.get_conclusion(double["id"])["status"] == "invalid"


def test_conflict_marks_conclusion_conflicted_not_guessed(budget_lib, clock):
    lib, total = budget_lib["lib"], budget_lib["total"]
    clock.advance(hours=1)
    lib.assert_fact("Team Gamma", "budget", 99, "2026-03-01")  # disagrees
    conclusion = lib.get_conclusion(total["id"])
    assert conclusion["status"] == "conflicted"
    assert conclusion["value"] is None


def test_supports_track_exact_facts(budget_lib):
    lib, total = budget_lib["lib"], budget_lib["total"]
    supports = {s["id"] for s in lib.get_conclusion(total["id"])["supports"]}
    assert supports == set(budget_lib["facts"].values())
