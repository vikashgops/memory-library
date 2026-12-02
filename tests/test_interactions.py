"""Feature interactions: branching x deletion x replay x lineage.

These target the seams where separately-correct features could combine
incorrectly.
"""


def test_deletion_retracts_facts_across_all_branches(budget_lib):
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    lib.delete_source(budget_lib["source"])
    # the copied facts in the branch referenced the same source
    assert lib.current_facts("main") == []
    assert lib.current_facts("experiment") == []
    for branch in ("main", "experiment"):
        for conclusion in lib.conclusions(branch, include_closed=True):
            assert conclusion["status"] == "invalid"


def test_stacking_conflicts_through_merges_keeps_one_record(budget_lib):
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    # main gains a second opinion about Gamma: 25 (original) vs 28
    lib.assert_fact("Team Gamma", "budget", 28, "2026-03-01")
    # the branch develops a third opinion: 32
    lib.correct_fact(
        lib.value_of("Team Gamma", "budget", branch="experiment")["fact_id"], 32)
    lib.merge_branch("experiment")

    open_conflicts = lib.conflicts(open_only=True)
    assert len(open_conflicts) == 1
    assert len(open_conflicts[0]["fact_ids"]) == 3
    answer = lib.value_of("Team Gamma", "budget")
    assert sorted(c["value"] for c in answer["candidates"]) == [25, 28, 32]


def test_replay_across_a_deletion_boundary(budget_lib, clock):
    lib = budget_lib["lib"]
    clock.advance(hours=1)
    delete_seq = len(lib.events()) + 1
    lib.delete_source(budget_lib["source"])

    before = lib.replay(to_seq=delete_seq - 1)
    assert before.value_of("Team Alpha", "budget")["value"] == 40
    assert before.get_conclusion(budget_lib["total"]["id"])["value"] == 95

    after = lib.replay()  # full log, deletion included
    assert after.value_of("Team Alpha", "budget")["status"] == "unknown"
    # and even the pre-deletion replay no longer contains the private text,
    # because the log itself was scrubbed
    assert "Alpha 40" not in str(before.snapshot())


def test_merge_then_delete_then_split_lineage(budget_lib, clock):
    """A long chain of everything, then replay must still agree."""
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    lib.correct_fact(
        lib.value_of("Team Gamma", "budget", branch="experiment")["fact_id"], 32)
    report = lib.merge_branch("experiment")
    lib.resolve_conflict(lib.conflicts(open_only=True)[0]["id"],
                         report["conflicts"][0]["incoming"])
    clock.advance(hours=1)
    lib.merge_entities("Team Alpha", "Team Beta")
    lib.split_entity("Team Alpha", "Team Beta")
    clock.advance(hours=1)
    lib.delete_source(budget_lib["source"])

    assert lib.replay().snapshot() == lib.snapshot()
    total = lib.get_conclusion(budget_lib["total"]["id"])
    assert total["status"] == "invalid"


def test_branch_derivations_are_independent(budget_lib):
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    lib.correct_fact(
        lib.value_of("Team Alpha", "budget", branch="experiment")["fact_id"], 100)
    main_total = lib.get_conclusion(budget_lib["total"]["id"])
    branch_total = lib.conclusions("experiment")[0]
    assert main_total["value"] == 95          # untouched by the branch edit
    assert branch_total["value"] == 155
    # supports point at branch-local copies, not main's facts
    main_fact_ids = {f["id"] for f in lib.current_facts("main")}
    for support in branch_total["supports"]:
        assert support["id"] not in main_fact_ids


def test_proof_after_merge_names_the_winning_lineage(budget_lib):
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    lib.correct_fact(
        lib.value_of("Team Gamma", "budget", branch="experiment")["fact_id"], 32)
    report = lib.merge_branch("experiment")
    winner = report["conflicts"][0]["incoming"]
    lib.resolve_conflict(lib.conflicts(open_only=True)[0]["id"], winner)

    proof = lib.proof(budget_lib["total"]["id"])
    gamma_supports = [
        s["proof"] for s in proof["supports"]
        if s["kind"] == "fact"
        and s["proof"]["fact"]["predicate"] == "budget"
        and s["proof"]["fact"]["value"] == 32]
    assert len(gamma_supports) == 1
    assert gamma_supports[0]["fact"]["branched_from"] is not None


def test_conclusion_supports_follow_corrections(budget_lib, clock):
    """After a correction, the conclusion must rest on the NEW version."""
    lib = budget_lib["lib"]
    clock.advance(hours=1)
    new_id = lib.correct_fact(budget_lib["facts"]["Team Beta"], 35)
    supports = {s["id"]
                for s in lib.get_conclusion(budget_lib["total"]["id"])["supports"]}
    assert new_id in supports
    assert budget_lib["facts"]["Team Beta"] not in supports
