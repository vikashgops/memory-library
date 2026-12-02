"""Two-clock semantics: valid time vs recorded time."""


def test_correction_creates_a_new_version_not_an_overwrite(lib, clock):
    fact_id = lib.assert_fact("Team Beta", "budget", 30, "2026-03-01")
    clock.advance(hours=2)
    new_id = lib.correct_fact(fact_id, 35)

    assert new_id != fact_id
    old = lib.get_fact(fact_id)
    assert old["superseded_at"] is not None        # old version closed, not deleted
    assert lib.value_of("Team Beta", "budget")["value"] == 35


def test_recorded_time_travel_shows_what_we_knew_then(lib, clock):
    lib.assert_fact("Team Beta", "budget", 30, "2026-03-01")
    clock.advance(hours=2)
    beta = lib.value_of("Team Beta", "budget")["fact_id"]
    clock.advance(hours=1)
    lib.correct_fact(beta, 35)

    before = lib.knowledge_at("2026-03-01T10:30:00",
                              entity="Team Beta", predicate="budget")
    assert [r["value"] for r in before] == [30]    # what we knew then
    # A belief state holds exactly one version: once the correction lands,
    # 30 is no longer what the system believes.
    after = lib.knowledge_at("2026-03-01T12:00:01",
                             entity="Team Beta", predicate="budget")
    assert [r["value"] for r in after] == [35]


def test_valid_time_window(lib):
    lib.assert_fact("Server", "status", "maintenance",
                    valid_from="2026-03-10", valid_to="2026-03-12")
    assert lib.value_of("Server", "status", valid_at="2026-03-11")["value"] == \
        "maintenance"
    assert lib.value_of("Server", "status", valid_at="2026-03-09")["status"] == \
        "unknown"
    assert lib.value_of("Server", "status", valid_at="2026-03-13")["status"] == \
        "unknown"


def test_valid_time_vs_recorded_time_are_independent(lib, clock):
    # On 1 March we record a fact about 1 February.
    lib.assert_fact("Team Alpha", "budget", 40, valid_from="2026-02-01")
    # It answers the valid-time question...
    assert lib.value_of("Team Alpha", "budget", valid_at="2026-02-15")["value"] == 40
    # ...but on 15 February the system knew nothing yet.
    assert lib.knowledge_at("2026-02-15T00:00:00") == []


def test_fact_history_lists_all_versions(lib, clock):
    lib.assert_fact("Team Beta", "budget", 30, "2026-03-01")
    clock.advance(hours=1)
    lib.correct_fact(lib.value_of("Team Beta", "budget")["fact_id"], 35)
    history = lib.fact_history("Team Beta", "budget")
    assert [h["value"] for h in history] == [30, 35]
    assert [h["current"] for h in history] == [False, True]


def test_retraction_removes_fact_from_current_knowledge(lib, clock):
    fact_id = lib.assert_fact("Team Beta", "budget", 30, "2026-03-01")
    clock.advance(hours=1)
    lib.retract_fact(fact_id)
    assert lib.value_of("Team Beta", "budget")["status"] == "unknown"
    # ...but the past is unchanged.
    assert lib.knowledge_at("2026-03-01T09:30:00",
                            entity="Team Beta", predicate="budget") != []
