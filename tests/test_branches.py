"""Branches and merges."""


def test_branch_copies_current_facts_and_conclusions(budget_lib):
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    assert lib.value_of("Team Alpha", "budget", branch="experiment")["value"] == 40
    branch_totals = lib.conclusions("experiment")
    assert len(branch_totals) == 1
    assert branch_totals[0]["value"] == 95
    # the copy is independent: editing the branch leaves main alone
    exp_fact = lib.value_of("Team Alpha", "budget", branch="experiment")["fact_id"]
    lib.correct_fact(exp_fact, 41)
    assert lib.value_of("Team Alpha", "budget")["value"] == 40


def test_merge_absorbs_agreements_without_duplicates(budget_lib):
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    report = lib.merge_branch("experiment")
    assert len(report["skipped"]) == 3
    assert report["conflicts"] == []
    assert len(lib.current_facts("main")) == 3  # nothing duplicated


def test_merge_adds_genuinely_new_facts(budget_lib):
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    lib.assert_fact("Team Delta", "budget", 10, "2026-03-01", branch="experiment")
    report = lib.merge_branch("experiment")
    assert len(report["added"]) == 1
    assert lib.value_of("Team Delta", "budget")["value"] == 10


def test_conflicting_edits_merge_as_conflict_not_overwrite(budget_lib):
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    exp_fact = lib.value_of("Team Gamma", "budget", branch="experiment")["fact_id"]
    lib.correct_fact(exp_fact, 32)                       # branch says 32
    main_fact = lib.value_of("Team Gamma", "budget")["fact_id"]
    lib.correct_fact(main_fact, 28)                      # main says 28

    report = lib.merge_branch("experiment")
    assert len(report["conflicts"]) == 1
    # main's value was not silently replaced; both versions are present
    answer = lib.value_of("Team Gamma", "budget")
    assert answer["status"] == "conflict"
    assert sorted(c["value"] for c in answer["candidates"]) == [28, 32]
    assert len(lib.conflicts(open_only=True)) == 1


def test_resolving_merge_conflict_recomputes_conclusions(budget_lib):
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    lib.correct_fact(
        lib.value_of("Team Gamma", "budget", branch="experiment")["fact_id"], 32)
    report = lib.merge_branch("experiment")
    conflict = lib.conflicts(open_only=True)[0]
    lib.resolve_conflict(conflict["id"], report["conflicts"][0]["incoming"])
    assert lib.value_of("Team Gamma", "budget")["value"] == 32
    assert lib.get_conclusion(budget_lib["total"]["id"])["value"] == 102


def test_nested_branch_from_a_branch(budget_lib):
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    lib.correct_fact(
        lib.value_of("Team Alpha", "budget", branch="experiment")["fact_id"], 50)
    lib.create_branch("sub-experiment", from_branch="experiment")
    assert lib.value_of("Team Alpha", "budget", branch="sub-experiment")["value"] == 50
    assert lib.value_of("Team Alpha", "budget", branch="main")["value"] == 40


def test_conflict_stays_inside_its_branch(budget_lib):
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    lib.assert_fact("Team Gamma", "budget", 99, "2026-03-01", branch="experiment")
    # the branch is conflicted...
    assert lib.value_of("Team Gamma", "budget", branch="experiment")["status"] == "conflict"
    assert len(lib.conflicts("experiment", open_only=True)) == 1
    # ...main is untouched, including its derived total
    assert lib.value_of("Team Gamma", "budget")["value"] == 25
    assert lib.conflicts("main", open_only=True) == []
    assert lib.get_conclusion(budget_lib["total"]["id"])["value"] == 95


def test_creating_an_existing_branch_fails(budget_lib):
    lib = budget_lib["lib"]
    lib.create_branch("experiment")
    import pytest
    from memorylib import BranchExists
    with pytest.raises(BranchExists):
        lib.create_branch("experiment")
