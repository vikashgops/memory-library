"""Entity merge and undo (split)."""


def _two_rahuls(lib):
    lib.assert_fact("Rahul (intern)", "mentor", "Priya", "2026-03-01")
    lib.assert_fact("Rahul (intern)", "level", "L1", "2026-03-01")
    lib.assert_fact("Rahul (manager)", "team", "Alpha", "2026-03-01")


def test_merge_moves_facts_to_the_survivor(lib):
    _two_rahuls(lib)
    result = lib.merge_entities("Rahul (intern)", "Rahul (manager)")
    assert result["moved_facts"] == 1
    # the dropped name still resolves, now to the survivor's facts
    assert lib.value_of("Rahul (manager)", "mentor")["value"] == "Priya"
    assert lib.value_of("Rahul (intern)", "team")["value"] == "Alpha"


def test_split_restores_exactly_the_moved_facts(lib):
    _two_rahuls(lib)
    lib.merge_entities("Rahul (intern)", "Rahul (manager)")
    lib.split_entity("Rahul (intern)", "Rahul (manager)")

    assert lib.value_of("Rahul (intern)", "mentor")["value"] == "Priya"
    assert lib.value_of("Rahul (intern)", "level")["value"] == "L1"
    assert lib.value_of("Rahul (manager)", "mentor")["status"] == "unknown"
    assert lib.value_of("Rahul (manager)", "team")["value"] == "Alpha"


def test_split_does_not_take_back_facts_written_while_merged(lib, clock):
    _two_rahuls(lib)
    lib.merge_entities("Rahul (intern)", "Rahul (manager)")
    clock.advance(hours=1)
    # The survivor here is the intern; anything written while merged lands
    # on the survivor and a later split cannot know it was meant otherwise.
    lib.assert_fact("Rahul (manager)", "laptop", "MacBook", "2026-03-01")
    lib.split_entity("Rahul (intern)", "Rahul (manager)")
    assert lib.value_of("Rahul (intern)", "laptop")["value"] == "MacBook"
    assert lib.value_of("Rahul (manager)", "laptop")["status"] == "unknown"


def test_split_without_a_merge_fails(lib):
    import pytest
    from memorylib import NotFound
    lib.add_entity("Solo Person")
    with pytest.raises(NotFound):
        lib.split_entity("Solo Person", "Solo Person")


def test_merge_then_split_keeps_conclusions_correct(lib, clock):
    _two_rahuls(lib)
    total = lib.derive("count_facts", {"predicate": "mentor"})
    assert total["value"] == 1
    lib.merge_entities("Rahul (intern)", "Rahul (manager)")
    lib.split_entity("Rahul (intern)", "Rahul (manager)")
    assert lib.get_conclusion(total["id"])["value"] == 1
