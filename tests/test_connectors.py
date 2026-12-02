"""Connector tests - offline fixtures shaped like the real feeds.

These fixtures are synthetic data in the real feeds' formats; live
fetching itself is not tested here (no network in tests).
"""

import pytest

from memorylib import MemoryLibrary
from memorylib.connectors import statuspage, usgs

INCIDENT = {
    "id": "testinc123",
    "name": "Incident with Widgets",
    "impact": "minor",
    "status": "resolved",
    "created_at": "2026-11-11T20:22:20.729Z",
    "components": [{"name": "Widgets", "status": "degraded_performance"}],
    "incident_updates": [
        {"id": "upd-3", "status": "resolved",
         "body": "This incident has been resolved.",
         "created_at": "2026-11-11T20:26:23.897Z"},
        {"id": "upd-2", "status": "monitoring",
         "body": "Widgets is operating normally.",
         "created_at": "2026-11-11T20:26:20.931Z"},
        {"id": "upd-1", "status": "investigating",
         "body": "We are investigating reports of degraded performance "
                 "for Widgets",
         "created_at": "2026-11-11T20:22:20.861Z"},
    ],
}

QUAKE_FEED = {
    "metadata": {"count": 2, "title": "USGS All Earthquakes, Past Day"},
    "features": [
        {"id": "nc001",
         "properties": {"mag": 1.5, "place": "7 km SE of Testville, CA",
                        "time": 1794429084850, "updated": 1794429179657,
                        "tsunami": 0},
         "geometry": {"coordinates": [-122.5, 38.8, 7.1]}},
        {"id": "nc002",
         "properties": {"mag": 2.4, "place": "3 km W of Example City, CA",
                        "time": 1794429484850, "updated": 1794429484850,
                        "tsunami": 0},
         "geometry": {"coordinates": [-122.1, 38.1, 3.3]}},
    ],
}


@pytest.fixture
def lib():
    return MemoryLibrary(":memory:")


# -- statuspage ---------------------------------------------------------------


def test_incident_updates_are_a_timeline_not_corrections(lib):
    report = statuspage.ingest_incident(lib, INCIDENT, "2026-11-11T20:53:10Z")
    assert report["updates_ingested"] == 3
    entity = report["entity"]
    # the current answer is the latest update
    assert lib.value_of(entity, "incident_status")["value"] == "resolved"
    # and each update keeps its own closed valid window
    history = lib.fact_history(entity, "incident_status")
    assert [(h["value"]) for h in history] == [
        "investigating", "monitoring", "resolved"]
    by_value = {h["value"]: h for h in history}
    assert by_value["investigating"]["valid_to"] is not None
    assert by_value["monitoring"]["valid_to"] is not None
    assert by_value["resolved"]["valid_to"] is None
    # sequential statuses are a progression, not a conflict
    assert lib.conflicts("main", open_only=True) == []


def test_incident_valid_time_queries_answer_mid_incident(lib):
    statuspage.ingest_incident(lib, INCIDENT, "2026-11-11T20:53:10Z")
    entity = statuspage.entity_name(INCIDENT)
    at_2025 = lib.value_of(entity, "incident_status",
                           valid_at="2026-11-11T20:25:00")
    assert at_2025["status"] == "value"
    assert at_2025["value"] == "investigating"
    at_2026_21 = lib.value_of(entity, "incident_status",
                              valid_at="2026-11-11T20:26:21")
    assert at_2026_21["value"] == "monitoring"


def test_incident_reingest_is_fully_idempotent(lib):
    statuspage.ingest_incident(lib, INCIDENT, "2026-11-11T20:53:10Z")
    n_facts = len(lib.current_facts())
    n_sources = len(lib.sources())
    again = statuspage.ingest_incident(lib, INCIDENT, "2026-11-11T20:56:39Z")
    assert again["updates_ingested"] == 0
    assert len(lib.current_facts()) == n_facts
    assert len(lib.sources()) == n_sources


def test_incident_partial_replay_then_completion_closes_windows(lib):
    entity = statuspage.entity_name(INCIDENT)
    statuspage.ingest_incident(lib, INCIDENT, "2026-11-11T20:23:00Z", up_to=1)
    assert lib.value_of(entity, "incident_status")["value"] == "investigating"
    statuspage.ingest_incident(lib, INCIDENT, "2026-11-11T20:53:10Z")
    assert lib.value_of(entity, "incident_status")["value"] == "resolved"
    mid = lib.value_of(entity, "incident_status",
                       valid_at="2026-11-11T20:25:00")
    assert mid["value"] == "investigating"
    history = lib.fact_history(entity, "incident_status")
    # the live version of "investigating" now has a closed window
    live = next(h for h in history
                if h["value"] == "investigating" and h["current"])
    assert live["valid_to"] is not None


def test_malformed_incident_fails_before_any_write(lib):
    import copy

    bad = copy.deepcopy(INCIDENT)
    bad["incident_updates"][1]["created_at"] = "NOT-A-DATE"
    with pytest.raises(ValueError, match="unparseable created_at"):
        statuspage.ingest_incident(lib, bad, "2026-11-11T20:53:10Z")
    assert lib.current_facts() == []
    assert lib.sources() == []


def test_component_status_is_current_reported_value(lib):
    statuspage.ingest_incident(lib, INCIDENT, "2026-11-11T20:53:10Z")
    current = lib.value_of("Widgets", "component_status_reported")
    assert current["status"] == "value"
    assert current["value"] == "degraded_performance"


# -- usgs ---------------------------------------------------------------------


def test_usgs_ingest_creates_facts_with_verbatim_excerpts(lib):
    report = usgs.ingest_feed(lib, QUAKE_FEED, "2026-11-11T20:30:00Z")
    assert report["events"] == 2
    entity = usgs.entity_name("nc001")
    assert entity == "USGS event nc001"
    for predicate in ("magnitude", "place", "depth_km", "tsunami_flag"):
        current = lib.value_of(entity, predicate)
        assert current["status"] == "value", predicate
        fact = lib.get_fact(current["fact_id"])
        source = lib.get_source(fact["source_id"])
        assert fact["excerpt"] and fact["excerpt"] in source["content"]


def test_usgs_reingest_is_fully_idempotent(lib):
    usgs.ingest_feed(lib, QUAKE_FEED, "2026-11-11T20:30:00Z")
    n_facts = len(lib.current_facts())
    n_sources = len(lib.sources())
    again = usgs.ingest_feed(lib, QUAKE_FEED, "2026-11-11T20:35:00Z")
    assert again["new"] == [] and again["corrected"] == []
    assert again["unchanged"] == 2
    assert len(lib.current_facts()) == n_facts
    assert len(lib.sources()) == n_sources


def test_usgs_revision_corrects_in_place_without_forking_the_entity(lib):
    import copy

    usgs.ingest_feed(lib, QUAKE_FEED, "2026-11-11T20:30:00Z")
    revised = copy.deepcopy(QUAKE_FEED)
    feature = revised["features"][0]
    feature["properties"]["place"] = "8 km SE of Testville, CA"
    feature["properties"]["mag"] = 1.9
    feature["properties"]["updated"] = 1794430000000
    report = usgs.ingest_feed(lib, revised, "2026-11-11T20:40:00Z")
    assert {c["predicate"] for c in report["corrected"]} == {"magnitude",
                                                             "place"}
    entity = usgs.entity_name("nc001")
    assert lib.value_of(entity, "magnitude")["value"] == 1.9
    assert lib.value_of(entity, "place")["value"] == "8 km SE of Testville, CA"
    # no forked stale entity: the old name resolves to nothing
    assert lib.resolve_entity("7 km SE of Testville, CA (nc001)") is None
    # and the revision history kept both versions with distinct sources
    history = lib.fact_history(entity, "magnitude")
    assert [h["value"] for h in history] == [1.5, 1.9]
    assert len({h["source_id"] for h in history}) == 2


def test_usgs_malformed_feature_is_skipped_explicitly(lib):
    import copy

    bad = copy.deepcopy(QUAKE_FEED)
    del bad["features"][0]["properties"]["mag"]
    report = usgs.ingest_feed(lib, bad, "2026-11-11T20:30:00Z")
    assert report["events"] == 1
    assert report["skipped"][0]["id"] == "nc001"
    assert "missing/invalid mag" in report["skipped"][0]["problems"]


# -- fetch boundary -------------------------------------------------------------


def test_fetch_boundary_rejects_non_https_and_foreign_hosts():
    from memorylib.connectors._fetch import fetch_json

    with pytest.raises(ValueError, match="non-https"):
        fetch_json("http://earthquake.usgs.gov/x", ("usgs.gov",))
    with pytest.raises(ValueError, match="unexpected host"):
        fetch_json("https://127.0.0.1/feed", ("usgs.gov",))
    with pytest.raises(ValueError, match="unexpected host"):
        fetch_json("https://example.com/feed", ("usgs.gov",))
    # the real hosts pass the check (no network call made here)
    from memorylib.connectors._fetch import _check_url
    _check_url("https://earthquake.usgs.gov/feed", ("usgs.gov",))
    _check_url("https://www.githubstatus.com/api", ("githubstatus.com",))


def test_provider_editing_a_timestamp_reconciles_without_forking(lib):
    import copy

    statuspage.ingest_incident(lib, INCIDENT, "2026-11-11T20:53:10Z")
    edited = copy.deepcopy(INCIDENT)
    for upd in edited["incident_updates"]:
        if upd["id"] == "upd-2":
            upd["created_at"] = "2026-11-11T20:25:00.000Z"
    report = statuspage.ingest_incident(lib, edited, "2026-11-11T21:00:00Z")
    assert report["reconciled"]  # the edited update was reconciled
    entity = statuspage.entity_name(INCIDENT)
    # still one live fact per update - no forked stale twin, no conflict
    live = [f for f in lib.current_facts()
            if f["predicate"] == "incident_status"]
    assert len(live) == 3
    assert lib.conflicts("main", open_only=True) == []
    # and the timeline moved to the edited instant
    history = lib.fact_history(entity, "incident_status")
    monitoring = next(h for h in history
                      if h["value"] == "monitoring" and h["current"])
    assert monitoring["valid_from"].startswith("2026-11-11T20:25:00")


def test_provider_body_only_edit_refreshes_evidence_in_place(lib):
    import copy

    statuspage.ingest_incident(lib, INCIDENT, "2026-11-11T20:53:10Z")
    entity = statuspage.entity_name(INCIDENT)
    before = lib.fact_history(entity, "incident_status")
    edited = copy.deepcopy(INCIDENT)
    for upd in edited["incident_updates"]:
        if upd["id"] == "upd-1":
            upd["body"] = "Investigating degraded performance for Widgets."
    report = statuspage.ingest_incident(lib, edited, "2026-11-11T21:00:00Z")
    assert report["reconciled"] == ["upd-1"]
    after = lib.fact_history(entity, "incident_status")
    live = [h for h in after if h["current"]]
    assert len(live) == 3  # no new fact for a body-only edit
    investigating = next(h for h in live if h["value"] == "investigating")
    source = lib.get_source(investigating["source_id"])
    assert "Investigating degraded performance" in source["content"]
    assert len(after) > len(before)  # the earlier belief is preserved
