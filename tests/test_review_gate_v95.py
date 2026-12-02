"""Review-gate scoping + demo artifact regressions (v9.5).

The staging branch fork copies every current main fact, so "on the
branch" is not "proposed by this import". These tests pin the boundary:
the review panel lists exactly the import's own staged facts (durable
across a server restart), confirm refuses any other id, re-ingesting
captured feeds adds nothing, and re-running the demo derives no
duplicate conclusions.
"""
import importlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

FIX = Path(__file__).resolve().parent.parent / \
    "memorylib" / "connectors" / "fixtures"
ROOT = Path(__file__).resolve().parent.parent
INCIDENT_ID = "1h2wbly1y72t"
INCIDENT_ENTITY = f"Incident with Webhooks ({INCIDENT_ID})"


def _ingest_real(lib):
    from memorylib.connectors import statuspage, usgs
    inc = statuspage.find_incident(
        json.load(open(FIX / "github_incidents_2026-11-11T2053Z.json")),
        INCIDENT_ID)
    statuspage.ingest_incident(lib, inc, "2026-11-11T20:53:00Z")
    usgs.ingest_feed(
        lib, json.load(open(FIX / "usgs_all_day_2026-11-11T2030Z.json")),
        "2026-11-11T20:30:00Z")


def _dupe_active_facts(lib):
    seen, dupes = {}, []
    for f in lib.current_facts("main"):
        key = (f["entity_id"], f["predicate"], f["value"],
               f["valid_from"], f["valid_to"])
        if key in seen:
            dupes.append(f["id"])
        seen[key] = f["id"]
    return dupes


# ------------------------------------------------------- connector regression
def test_repeated_incident_ingest_never_duplicates():
    """Ingesting the same incident twice (any fetched_at) adds zero
    facts and zero sources."""
    from memorylib import MemoryLibrary
    from memorylib.connectors import statuspage
    lib = MemoryLibrary()
    inc = statuspage.find_incident(
        json.load(open(FIX / "github_incidents_2026-11-11T2053Z.json")),
        INCIDENT_ID)
    statuspage.ingest_incident(lib, inc, "2026-11-11T20:53:00Z")
    n_facts, n_sources = len(lib.current_facts("main")), len(lib.sources())
    statuspage.ingest_incident(lib, inc, "2026-11-11T21:05:00Z")
    assert len(lib.current_facts("main")) == n_facts
    assert len(lib.sources()) == n_sources
    assert _dupe_active_facts(lib) == []


# ------------------------------------------------------- review-gate scoping
@pytest.fixture()
def populated_api(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "demo.db"))
    monkeypatch.chdir(tmp_path)
    import api.main as m
    importlib.reload(m)
    _ingest_real(m.lib)
    from fastapi.testclient import TestClient
    return m, TestClient(m.app, raise_server_exceptions=False)


def _upload(client, title="UnrelatedDoc"):
    import docx
    d = docx.Document()
    d.core_properties.title = title
    d.add_heading("S", level=1)
    d.add_paragraph("a document with nothing to do with the incident.")
    buf = io.BytesIO()
    d.save(buf)
    buf.seek(0)
    r = client.post("/import", files={"file": ("unrelated.docx", buf,
                                               "application/octet-stream")})
    assert r.status_code == 200, r.text
    return r.json()


def test_staging_lists_only_the_imports_own_candidates(populated_api):
    """An unrelated upload on a populated db lists ONLY its own facts -
    no inherited incident/USGS copies - and still does after a restart."""
    m, client = populated_api
    data = _upload(client)
    entities = {f["entity"] for f in data["facts"]}
    assert entities == {"UnrelatedDoc"}, entities
    assert data["facts"], "the import's own facts must be listed"

    importlib.reload(m)  # simulate a server restart over the same db
    from fastapi.testclient import TestClient
    client2 = TestClient(m.app, raise_server_exceptions=False)
    review = client2.get(f"/import/{data['branch']}")
    assert review.status_code == 200
    assert {f["entity"] for f in review.json()["facts"]} == {"UnrelatedDoc"}


def test_confirm_rejects_foreign_fact_ids(populated_api):
    """Confirming an id this import did not stage - the inherited fork
    copy OR its main-side original - is refused, main untouched; the
    honest confirm of the import's own ids still works."""
    m, client = populated_api
    lib = m.lib
    data = _upload(client)
    eid = lib.resolve_entity(INCIDENT_ENTITY)
    fork_copy = [f["id"] for f in
                 lib.current_facts(data["branch"], entity_id=eid)
                 if json.loads(f["value"]) == "investigating"][0]
    main_original = [f["id"] for f in
                     lib.current_facts("main", entity_id=eid)
                     if json.loads(f["value"]) == "investigating"][0]
    own = [f["fact_id"] for f in data["facts"]]
    before = len(lib.current_facts("main"))

    for foreign in (fork_copy, main_original):
        r = client.post(f"/import/{data['branch']}/confirm",
                        json={"accepted_fact_ids": own + [foreign]})
        assert r.status_code == 400, \
            f"foreign fact id accepted: {r.status_code} {r.text[:200]}"
        assert len(lib.current_facts("main")) == before, "main changed"

    r2 = client.post(f"/import/{data['branch']}/confirm",
                     json={"accepted_fact_ids": own})
    assert r2.status_code == 200, r2.text
    assert lib.value_of("UnrelatedDoc", "section_1_s")["status"] == "value"
    # not one inherited copy reached main: the incident's facts are
    # exactly as before (the confirmed document's own content plus its
    # identity bookkeeping are the only additions)
    assert len(lib.current_facts("main", entity_id=eid)) == 3
    assert _dupe_active_facts(lib) == []


def test_partial_confirm_then_reconfirm_absorbs(populated_api):
    """Re-confirming an already-confirmed staged id absorbs it instead
    of duplicating or erroring."""
    m, client = populated_api
    lib = m.lib
    data = _upload(client)
    own = [f["fact_id"] for f in data["facts"]]
    r1 = client.post(f"/import/{data['branch']}/confirm",
                     json={"accepted_fact_ids": own})
    assert r1.status_code == 200
    before = len(lib.current_facts("main"))
    r2 = client.post(f"/import/{data['branch']}/confirm",
                     json={"accepted_fact_ids": own})
    assert r2.status_code == 200
    assert len(lib.current_facts("main")) == before
    assert r2.json()["asserted"] == []


# ------------------------------------------------------- derive idempotency
def test_derive_reuses_the_same_question():
    """Deriving the same rule+params twice returns the SAME conclusion;
    list order in params is irrelevant to the question's identity."""
    from memorylib import MemoryLibrary
    lib = MemoryLibrary()
    src = lib.add_source("sheet", "Alpha 40, Beta 30.")
    alpha = lib.assert_fact("Alpha", "budget", 40, "2026-03-01",
                            source_id=src, excerpt="Alpha 40")
    lib.assert_fact("Beta", "budget", 30, "2026-03-01",
                    source_id=src, excerpt="Beta 30")
    first = lib.derive("sum_values", {
        "entities": ["Alpha", "Beta"], "predicate": "budget"})
    second = lib.derive("sum_values", {
        "entities": ["Beta", "Alpha"], "predicate": "budget"})
    assert second["id"] == first["id"]
    assert len(lib.conclusions("main", include_closed=True)) == 1
    # and the reused conclusion answers from CURRENT facts
    lib.correct_fact(alpha, 45, source_id=src, excerpt="Alpha 40")
    third = lib.derive("sum_values", {
        "entities": ["Alpha", "Beta"], "predicate": "budget"})
    assert third["id"] == first["id"]
    assert third["value"] == 75
    # a genuinely different question still earns its own conclusion
    other = lib.derive("sum_values", {
        "entities": ["Alpha"], "predicate": "budget"})
    assert other["id"] != first["id"]


def test_demo_real_rerun_does_not_duplicate_conclusions(tmp_path):
    """Re-running demo_real leaves facts, sources AND conclusions
    unchanged."""
    db = str(tmp_path / "demo.db")
    for _ in range(2):
        r = subprocess.run(
            [sys.executable, str(ROOT / "demo_real.py"), "--db", db,
             "--usgs-only", "--file",
             str(FIX / "usgs_all_day_2026-11-11T2030Z.json")],
            capture_output=True, text=True, cwd=ROOT)
        assert r.returncode == 0, r.stderr[-500:]
    from memorylib import MemoryLibrary
    lib = MemoryLibrary(db)
    cons = lib.conclusions("main", include_closed=True)
    keys = [(c["rule"], json.dumps(c.get("params"), sort_keys=True))
            for c in cons]
    assert len(keys) == len(set(keys)), \
        f"duplicate conclusions after re-run: {keys}"
    assert _dupe_active_facts(lib) == []


# ------------------------------------------------------- shipped artifact
SHIP_DB = ROOT / "real_memory.db"


@pytest.mark.skipif(not SHIP_DB.exists(), reason="demo db not built")
def test_shipped_real_db_has_no_duplicate_active_facts():
    from memorylib import MemoryLibrary
    lib = MemoryLibrary(str(SHIP_DB))
    assert _dupe_active_facts(lib) == [], \
        f"duplicate active facts in shipped db: {_dupe_active_facts(lib)}"


@pytest.mark.skipif(not SHIP_DB.exists(), reason="demo db not built")
def test_shipped_db_conclusion_proofs_resolve_to_sources():
    from memorylib import MemoryLibrary
    lib = MemoryLibrary(str(SHIP_DB))
    cons = lib.conclusions("main")
    assert cons, "shipped db should carry derived conclusions"
    for c in cons:
        text = lib.render_proof(c["id"])
        assert "source:" in text, \
            f"conclusion {c['id']} proof cites no source"
