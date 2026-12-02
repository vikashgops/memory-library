"""Proof tracing: every answer explains itself back to sources."""


def test_proof_links_conclusion_to_facts_to_sources(budget_lib):
    lib, total = budget_lib["lib"], budget_lib["total"]
    proof = lib.proof(total["id"])

    assert proof["status"] == "valid"
    assert proof["value"] == 95
    assert len(proof["supports"]) == 3
    for support in proof["supports"]:
        assert support["kind"] == "fact"
        fp = support["proof"]
        assert fp["source"]["title"] == "Q1 budget sheet"
        assert fp["source"]["excerpt"]
        assert fp["events"]               # the asserting event is referenced
        assert fp["events"][0]["type"] == "fact.asserted"


def test_render_proof_is_human_readable(budget_lib):
    text = budget_lib["lib"].render_proof(budget_lib["total"]["id"])
    assert "= 95" in text
    assert "Team Alpha" in text
    assert "Q1 budget sheet" in text
    assert "sum_values" in text


def test_proof_marks_deleted_sources_as_unusable(budget_lib):
    lib = budget_lib["lib"]
    lib.delete_source(budget_lib["source"])
    text = lib.render_proof(budget_lib["total"]["id"])
    assert "invalid" in text


def test_proof_of_chained_conclusion_is_recursive(lib):
    def grand_total(view, params):
        return 2 * view.result_of(params["conclusion_id"])

    lib.assert_fact("Team Alpha", "budget", 40, "2026-03-01")
    lib.assert_fact("Team Beta", "budget", 30, "2026-03-01")
    half = lib.derive("sum_values", {
        "entities": ["Team Alpha", "Team Beta"], "predicate": "budget"})
    lib.register_rule("double_of", grand_total)
    double = lib.derive("double_of", {"conclusion_id": half["id"]})

    proof = lib.proof(double["id"])
    inner = proof["supports"][0]
    assert inner["kind"] == "conclusion"
    assert len(inner["proof"]["supports"]) == 2
