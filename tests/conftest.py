import pytest

from memorylib import ManualClock, MemoryLibrary


@pytest.fixture
def clock():
    return ManualClock("2026-03-01T09:00:00")


@pytest.fixture
def lib(clock):
    return MemoryLibrary(clock=clock)


@pytest.fixture
def budget_lib(lib):
    """Three team budgets from one source, with a derived total."""
    sheet = lib.add_source(
        "Q1 budget sheet", "Budgets: Alpha 40, Beta 30, Gamma 25 (lakhs).")
    facts = {}
    for team, amount in [("Team Alpha", 40), ("Team Beta", 30), ("Team Gamma", 25)]:
        facts[team] = lib.assert_fact(
            team, "budget", amount, "2026-03-01",
            source_id=sheet, excerpt=f"{team.split()[-1]} {amount}")
    total = lib.derive("sum_values", {
        "entities": ["Team Alpha", "Team Beta", "Team Gamma"],
        "predicate": "budget"})
    return {"lib": lib, "source": sheet, "facts": facts, "total": total}
