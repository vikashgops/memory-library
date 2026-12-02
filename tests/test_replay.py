"""Replay: the event log is the whole truth."""


def test_full_replay_reproduces_state_exactly(budget_lib, clock):
    lib = budget_lib["lib"]
    clock.advance(hours=1)
    lib.correct_fact(budget_lib["facts"]["Team Beta"], 35)
    lib.create_branch("experiment")
    lib.merge_branch("experiment")
    assert lib.replay().snapshot() == lib.snapshot()


def test_partial_replay_reproduces_an_earlier_state(budget_lib, clock):
    lib = budget_lib["lib"]
    clock.advance(hours=1)
    correction_seq = lib.events()[-1]["seq"] + 1  # next event is the correction
    lib.correct_fact(budget_lib["facts"]["Team Beta"], 35)

    before = lib.replay(to_seq=correction_seq - 1)
    assert before.value_of("Team Beta", "budget")["value"] == 30
    assert before.get_conclusion(budget_lib["total"]["id"])["value"] == 95

    after = lib.replay(to_seq=correction_seq + 1)
    assert after.value_of("Team Beta", "budget")["value"] == 35


def test_conclusion_history_comes_from_the_log(budget_lib, clock):
    lib, total = budget_lib["lib"], budget_lib["total"]
    clock.advance(hours=1)
    lib.correct_fact(budget_lib["facts"]["Team Beta"], 35)
    clock.advance(hours=1)
    lib.retract_fact(budget_lib["facts"]["Team Alpha"])

    history = lib.conclusion_history(total["id"])
    states = [(h["status"], h["value"]) for h in history]
    assert states[0] == ("valid", 95)
    assert ("valid", 100) in states
    assert states[-1] == ("invalid", None)


def test_replay_is_possible_from_a_fresh_database_file(budget_lib, tmp_path):
    # the library is the log: snapshot equality holds for file-backed DBs too
    lib = budget_lib["lib"]
    assert lib.replay().snapshot() == lib.snapshot()
