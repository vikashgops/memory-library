"""API smoke tests over the demo server (uses an isolated database file)."""

import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "test.db"))
    import api.main as api_main
    importlib.reload(api_main)
    return TestClient(api_main.app)


def test_full_flow_over_http(client):
    src = client.post("/sources", json={
        "title": "Sheet", "content": "Alpha 40, Beta 30"}).json()["id"]
    client.post("/facts", json={
        "entity": "Team Alpha", "predicate": "budget", "value": 40,
        "valid_from": "2026-03-01", "source_id": src, "excerpt": "Alpha 40"})
    client.post("/facts", json={
        "entity": "Team Beta", "predicate": "budget", "value": 30,
        "valid_from": "2026-03-01", "source_id": src, "excerpt": "Beta 30"})

    total = client.post("/derive", json={
        "rule": "sum_values",
        "params": {"entities": ["Team Alpha", "Team Beta"], "predicate": "budget"}
    }).json()
    assert total["status"] == "valid" and total["value"] == 70

    answer = client.get("/value", params={
        "entity": "Team Alpha", "predicate": "budget"}).json()
    assert answer == {"status": "value", "value": 40, "fact_id": answer["fact_id"]}

    proof = client.get(f"/proof/{total['id']}/text")
    assert "Team Alpha" in proof.text and "Sheet" in proof.text

    client.delete(f"/sources/{src}")
    total_after = client.get("/conclusions", params={"include_closed": True}).json()
    assert total_after[0]["status"] == "invalid"


def test_conflict_via_api_and_chat_refuses_to_guess(client):
    client.post("/facts", json={
        "entity": "Gamma", "predicate": "budget", "value": 25,
        "valid_from": "2026-03-01"})
    client.post("/facts", json={
        "entity": "Gamma", "predicate": "budget", "value": 32,
        "valid_from": "2026-03-01"})

    answer = client.get("/value", params={
        "entity": "Gamma", "predicate": "budget"}).json()
    assert answer["status"] == "conflict"

    chat = client.post("/ask", json={"question": "what is budget of Gamma"}).json()
    assert "conflicting" in chat["answer"]
    assert "25" in chat["answer"] and "32" in chat["answer"]


def test_chat_history_and_unknown_questions(client):
    client.post("/facts", json={
        "entity": "Gamma", "predicate": "budget", "value": 25,
        "valid_from": "2026-03-01"})
    chat = client.post("/ask", json={
        "question": "history of budget of Gamma"}).json()
    assert "25" in chat["answer"]

    fallback = client.post("/ask", json={"question": "hello there"}).json()
    assert "I can answer" in fallback["answer"]


def test_fact_detail_endpoint_feeds_conflict_panel(client):
    a = client.post("/facts", json={
        "entity": "Gamma", "predicate": "budget", "value": 25,
        "valid_from": "2026-03-01"}).json()["id"]
    detail = client.get(f"/facts/{a}").json()
    assert detail["fact"]["value"] == 25
    assert detail["events"][0]["type"] == "fact.asserted"


def test_history_labels_contested_versions_during_open_conflict(client):
    client.post("/facts", json={
        "entity": "Gamma", "predicate": "budget", "value": 25,
        "valid_from": "2026-03-01"})
    client.post("/facts", json={
        "entity": "Gamma", "predicate": "budget", "value": 32,
        "valid_from": "2026-03-01"})
    chat = client.post("/ask", json={
        "question": "history of budget of Gamma"}).json()["answer"]
    assert chat.count("open conflict") == 2      # both are honestly labeled
    assert "learned" in chat

    conflict = client.get("/conflicts?open_only=true").json()[0]
    keep = conflict["fact_ids"][0]
    client.post(f"/conflicts/{conflict['id']}/resolve",
                json={"keep_fact_id": keep})
    after = client.post("/ask", json={
        "question": "history of budget of Gamma"}).json()["answer"]
    assert "open conflict" not in after
    assert "superseded" in after


def test_server_restart_keeps_state(tmp_path, monkeypatch):
    """Durability: a fresh app object over the same file sees everything."""
    db = str(tmp_path / "restart.db")
    monkeypatch.setenv("MEMORY_DB", db)
    import api.main as api_main
    importlib.reload(api_main)
    first = TestClient(api_main.app)
    first.post("/facts", json={
        "entity": "Gamma", "predicate": "budget", "value": 25,
        "valid_from": "2026-03-01"})

    importlib.reload(api_main)  # simulate a restart
    second = TestClient(api_main.app)
    answer = second.get("/value", params={
        "entity": "Gamma", "predicate": "budget"}).json()
    assert answer["value"] == 25


def test_replay_endpoint(client):
    client.post("/facts", json={
        "entity": "Gamma", "predicate": "budget", "value": 25,
        "valid_from": "2026-03-01"})
    snap = client.get("/replay").json()
    assert len(snap["facts"]) == 1


def _seed_incident(client):
    client.post("/facts", json={
        "entity": "payments-api", "predicate": "current_version",
        "value": "2.14.0", "valid_from": "2026-11-10T14:18:00"})
    client.post("/facts", json={
        "entity": "payments-api", "predicate": "current_version",
        "value": "2.14.2", "valid_from": "2026-11-10T14:20:00"})
    client.post("/facts", json={
        "entity": "payments-api", "predicate": "status", "value": "degraded",
        "valid_from": "2026-11-10T14:02:00"})


def test_ask_tolerates_natural_spacing_and_alias(client):
    """'current version payment api' finds payments-api/current_version."""
    _seed_incident(client)
    chat = client.post("/ask", json={
        "question": "current version payment api"}).json()
    assert "conflicting" in chat["answer"]
    assert "2.14.0" in chat["answer"] and "2.14.2" in chat["answer"]

    exact = client.post("/ask", json={
        "question": "what is current_version of payments-api"}).json()
    assert "conflicting" in exact["answer"]

    status = client.post("/ask", json={
        "question": "whats the status of payments api"}).json()
    assert "degraded" in status["answer"]

    history = client.post("/ask", json={
        "question": "history of status of payments api"}).json()
    assert "Version history" in history["answer"]
    assert "degraded" in history["answer"]


def test_ask_unknown_entity_still_says_unknown(client):
    _seed_incident(client)
    chat = client.post("/ask", json={
        "question": "what is status of billing-worker"}).json()
    assert "don't know" in chat["answer"]
    # and the free-form path must not leak unfiltered results either
    chat = client.post("/ask", json={
        "question": "status billing worker"}).json()
    assert "don't know" in chat["answer"] or "I can answer" in chat["answer"]


def test_ask_disambiguates_near_identical_entities(client):
    """payment-api vs payments-api: never silently pick one."""
    _seed_incident(client)
    client.post("/facts", json={
        "entity": "payment-api", "predicate": "status", "value": "unknown-svc",
        "valid_from": "2026-11-10T14:45:00"})
    chat = client.post("/ask", json={
        "question": "status payment api"}).json()
    assert "ambiguous" in chat["answer"]
    assert "payments-api" in chat["answer"] and "payment-api" in chat["answer"]
    assert "unknown-svc" not in chat["answer"]
    # exact name still answers directly
    exact = client.post("/ask", json={
        "question": "what is status of payment-api"}).json()
    assert "unknown-svc" in exact["answer"]


def test_ask_disambiguates_similar_predicates(client):
    client.post("/facts", json={
        "entity": "svc", "predicate": "error_rate", "value": 1.5,
        "valid_from": "2026-11-10"})
    client.post("/facts", json={
        "entity": "svc", "predicate": "error-rate", "value": 2.5,
        "valid_from": "2026-11-10"})
    chat = client.post("/ask", json={
        "question": "what is error rate of svc"}).json()
    assert "ambiguous" in chat["answer"]
    assert "error_rate" in chat["answer"] and "error-rate" in chat["answer"]


def test_history_answer_shows_intraday_timestamps(client):
    _seed_incident(client)
    client.post("/facts", json={
        "entity": "payments-api", "predicate": "status", "value": "degraded",
        "valid_from": "2026-11-10T09:00:00"})
    fact = client.get("/facts", params={
        "entity": "payments-api", "predicate": "status"}).json()[0]
    client.post(f"/facts/{fact['id']}/correct", json={"value": "operational"})
    chat = client.post("/ask", json={
        "question": "history of status of payments-api"}).json()
    assert "UTC" in chat["answer"]
    assert ":" in chat["answer"].split("learned")[1][:30]


def test_import_review_confirm_flow_over_http(client, tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_UPLOADS", str(tmp_path / "uploads"))
    import api.main as api_main
    api_main.UPLOAD_DIR = tmp_path / "uploads"

    import docx
    doc = docx.Document()
    doc.core_properties.title = "Runbook"
    doc.add_heading("Overview", level=1)
    doc.add_paragraph("The payment service handles card charges.")
    path = tmp_path / "runbook.docx"
    doc.save(str(path))

    resp = client.post("/import", files={
        "file": ("runbook.docx", path.read_bytes(),
                 "application/vnd.openxmlformats-officedocument."
                 "wordprocessingml.document")})
    assert resp.status_code == 200, resp.text
    staged = resp.json()
    branch = staged["branch"]
    assert branch.startswith("import-runbook")
    assert staged["facts"], "staged import should propose facts"

    # nothing on main before the human confirm
    assert client.get("/value", params={
        "entity": "Runbook",
        "predicate": "section_1_overview"}).json()["status"] == "unknown"

    review = client.get(f"/import/{branch}").json()
    assert review["facts"] == staged["facts"]

    # the source inspector returns the raw captured content
    src_id = staged["facts"][0]["source_id"]
    source = client.get(f"/sources/{src_id}").json()
    assert "card charges" in source["content"]

    # explicit per-fact acceptance: only the first candidate is accepted
    accepted = [staged["facts"][0]["fact_id"]]
    merge = client.post(f"/import/{branch}/confirm",
                        json={"accepted_fact_ids": accepted}).json()
    assert merge["asserted"]
    assert client.get("/value", params={
        "entity": "Runbook",
        "predicate": "section_1_overview"}).json()["status"] == "value"
    # the unaccepted candidate stays off main
    assert client.get("/value", params={
        "entity": "Runbook",
        "predicate": "section_2_rollback"}).json()["status"] == "unknown"
    # accepting a fact that was never staged is rejected
    bad = client.post(f"/import/{branch}/confirm",
                      json={"accepted_fact_ids": ["f-doesnotexist"]})
    assert bad.status_code == 400


def test_import_rejects_unsupported_file_type(client):
    resp = client.post("/import", files={
        "file": ("notes.txt", b"plain text", "text/plain")})
    assert resp.status_code == 400
    assert "unsupported file type" in resp.json()["detail"]


def test_import_rejects_bad_magic_and_oversize(client, tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_UPLOADS", str(tmp_path / "uploads"))
    import api.main as api_main
    api_main.UPLOAD_DIR = tmp_path / "uploads"

    # wrong content for the declared type
    resp = client.post("/import", files={
        "file": ("fake.pdf", b"this is not a pdf", "application/pdf")})
    assert resp.status_code == 400
    assert "does not look like" in resp.json()["detail"]

    # over the size cap
    big = b"%PDF" + b"0" * (api_main.MAX_UPLOAD_BYTES)
    resp = client.post("/import", files={
        "file": ("big.pdf", big, "application/pdf")})
    assert resp.status_code == 413


def test_import_parser_failure_writes_nothing(client, tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_UPLOADS", str(tmp_path / "uploads"))
    import api.main as api_main
    api_main.UPLOAD_DIR = tmp_path / "uploads"

    corrupt = b"%PDF-1.4 broken bytes that are not a real document"
    resp = client.post("/import", files={
        "file": ("corrupt.pdf", corrupt, "application/pdf")})
    assert resp.status_code == 400
    assert "could not parse" in resp.json()["detail"]
    # no facts anywhere: main and every branch are empty
    assert client.get("/facts").json() == []
    # and no stray staging branch was left behind
    assert not [b for b in client.get("/branches").json()
                if b.startswith("import-")]


def test_search_endpoint_and_chat_search(client):
    src = client.post("/sources", json={
        "title": "Notes", "content": "The payment service runs on port 8080."
    }).json()["id"]
    client.post("/facts", json={
        "entity": "payment-api", "predicate": "current_version",
        "value": "v2.3", "valid_from": "2026-03-01",
        "source_id": src, "excerpt": "payment service"})

    result = client.get("/search", params={"q": "payment"}).json()
    assert result["facts"] and result["sources"]
    assert client.get("/search", params={"q": "refund"}).json()["facts"] == []

    answer = client.post("/ask", json={"question": "search payment"}).json()
    assert answer["answer"].startswith("Lexical search")
    assert "payment-api" in answer["answer"]


def test_confirmed_import_anchors_identity_unconfirmed_does_not(
        client, tmp_path, monkeypatch):
    """A same-title document staged but never confirmed must not claim the
    title; once confirmed, its identity is anchored on main and a later
    different same-title document is disambiguated instead of merged."""
    monkeypatch.setenv("MEMORY_UPLOADS", str(tmp_path / "uploads"))
    import api.main as api_main
    api_main.UPLOAD_DIR = tmp_path / "uploads"
    import docx
    from memorylib.importers import import_docx

    def make(name, title, body):
        doc = docx.Document()
        doc.core_properties.title = title
        doc.add_heading("Intro", level=1)
        doc.add_paragraph(body)
        path = tmp_path / name
        doc.save(str(path))
        return path

    first = make("one.docx", "Shared", "confirmed document text.")
    resp = client.post("/import", files={
        "file": ("one.docx", first.read_bytes(),
                 "application/vnd.openxmlformats-officedocument."
                 "wordprocessingml.document")})
    branch = resp.json()["branch"]

    # while unconfirmed, a direct library import of a different
    # same-title document to main claims the title freely
    other = make("other.docx", "Shared", "unrelated document text.")
    report = import_docx(api_main.lib, other)
    assert report["entity"] == "Shared"
    assert not report["corrected"] and not report["retracted"]

    # confirming the staged import anchors its identity on main; the
    # bookkeeping stays out of the /facts listing
    staged = client.get(f"/import/{branch}").json()["facts"]
    ids = [f["fact_id"] for f in staged]
    resp = client.post(f"/import/{branch}/confirm",
                       json={"accepted_fact_ids": ids})
    assert resp.status_code == 200, resp.text
    main_facts = client.get("/facts").json()
    assert all(not f["predicate"].startswith("document_parts_")
               and f["predicate"] != "document_path"
               for f in main_facts)

    # now a third, different same-title document must NOT merge with the
    # confirmed one
    third = make("third.docx", "Shared", "a third distinct document.")
    report = import_docx(api_main.lib, third)
    assert report["entity"] != "Shared"
    assert report["identity_note"]
    assert api_main.lib.value_of(
        "Shared", "section_1_intro")["status"] == "conflict" or \
        api_main.lib.value_of(
            report["entity"], "section_1_intro")["value"] == \
        "a third distinct document."


def test_stats_endpoint_counts_live_state(client):
    base = client.get("/stats").json()
    assert base == {"facts": 0, "sources": 0, "conclusions": 0,
                    "open_conflicts": 0}
    src = client.post("/sources", json={
        "title": "Sheet", "content": "Alpha 40"}).json()["id"]
    client.post("/facts", json={
        "entity": "Team Alpha", "predicate": "budget", "value": 40,
        "valid_from": "2026-03-01", "source_id": src, "excerpt": "Alpha 40"})
    client.post("/derive", json={"rule": "latest_value", "params": {
        "entity": "Team Alpha", "predicate": "budget"}})
    out = client.get("/stats").json()
    assert out == {"facts": 1, "sources": 1, "conclusions": 1,
                   "open_conflicts": 0}
    # a disagreeing second source opens exactly one conflict in the count
    src2 = client.post("/sources", json={
        "title": "Other", "content": "Alpha 55"}).json()["id"]
    client.post("/facts", json={
        "entity": "Team Alpha", "predicate": "budget", "value": 55,
        "valid_from": "2026-03-01", "source_id": src2, "excerpt": "Alpha 55"})
    out = client.get("/stats").json()
    assert out["facts"] == 2 and out["sources"] == 2
    assert out["open_conflicts"] == 1


def test_what_if_and_integrity_endpoints(client):
    src = client.post("/sources", json={
        "title": "Sheet", "content": "Alpha 40, Beta 30"}).json()["id"]
    for ent, amt in (("Team Alpha", 40), ("Team Beta", 30)):
        client.post("/facts", json={
            "entity": ent, "predicate": "budget", "value": amt,
            "valid_from": "2026-03-01", "source_id": src,
            "excerpt": f"{ent.split()[-1]} {amt}"})
    total = client.post("/derive", json={
        "rule": "sum_values",
        "params": {"entities": ["Team Alpha", "Team Beta"],
                   "predicate": "budget"}}).json()
    r = client.get("/what-if", params={"operation": "delete_source", "target": src})
    assert r.status_code == 200
    body = r.json()
    assert body["changes_store"] is False
    assert [c["id"] for c in body["conclusions_changed"]] == [total["id"]]
    # nothing happened
    assert client.get("/conclusions").json()[0]["status"] == "valid"
    assert client.get("/what-if", params={
        "operation": "delete_source", "target": "src-nope"}).status_code == 404
    assert client.get("/what-if", params={
        "operation": "bogus", "target": src}).status_code == 400
    ok = client.get("/integrity", params={"replay": "true"}).json()
    assert ok == {"ok": True, "problems": [], "replay_checked": True}


def test_api_survives_concurrent_requests(client):
    import threading
    src = client.post("/sources", json={
        "title": "S", "content": "reading 1 units"}).json()["id"]
    errs = []

    def worker(n):
        try:
            for i in range(25):
                r = client.post("/facts", json={
                    "entity": f"E{n}", "predicate": "p", "value": i % 3,
                    "valid_from": "2026-03-01", "source_id": src,
                    "excerpt": "reading 1"})
                assert r.status_code == 200, r.text
                assert client.get("/stats").status_code == 200
        except Exception as exc:  # noqa: BLE001
            errs.append(repr(exc))

    ts = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert errs == []
    assert client.get("/stats").json()["facts"] == 8 * 25
    assert client.get("/integrity", params={"replay": "true"}).json()["ok"]
