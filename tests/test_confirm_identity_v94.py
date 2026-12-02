"""Regression tests for the v9.4 repair (staged same-title collision +
confirm atomicity), adapted from the reviewer's acceptance probes.
Both failed on v9.3 by design; they must keep passing.
"""
import io
import json

import pytest

import docx
from fastapi.testclient import TestClient


@pytest.fixture()
def api(tmp_path, monkeypatch):
    """A fresh app+client per test, database and uploads in tmp_path."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "test.db"))
    import importlib
    import api.main as m
    importlib.reload(m)  # fresh MemoryLibrary per test
    yield m, TestClient(m.app, raise_server_exceptions=False)


def _docx_bytes(title: str, sections: dict[str, str]) -> io.BytesIO:
    d = docx.Document()
    d.core_properties.title = title
    for head, text in sections.items():
        d.add_heading(head, level=1)
        d.add_paragraph(text)
    buf = io.BytesIO()
    d.save(buf)
    buf.seek(0)
    return buf


def _upload(client, name, buf):
    r = client.post("/import", files={"file": (name, buf,
                                               "application/octet-stream")})
    assert r.status_code == 200, r.text
    return r.json()


def _main_section_facts(lib):
    return sorted((f["predicate"], json.loads(f["value"]))
                  for f in lib.current_facts("main")
                  if f["predicate"].startswith(("section_", "page_")))


# ------------------------------------------------------------------ 1
def test_staged_same_title_documents_do_not_conflate(api):
    """Two DIFFERENT documents sharing a title, uploaded in sequence and
    each confirmed (the ordinary review flow), must stay two documents on
    main: no shared entity, no fake conflict between them."""
    m, client = api
    x = _upload(client, "x.docx", _docx_bytes("Shared", {"S": "doc X text."}))
    y = _upload(client, "y.docx", _docx_bytes("Shared", {"S": "doc Y text."}))
    # the second staged import must already disambiguate (and say so)
    assert y["report"].get("identity_note"), \
        f"no identity_note on colliding staged import: {y['report']}"
    assert {f["entity"] for f in x["facts"]} != {f["entity"] for f in y["facts"]}, \
        "staged documents share an entity"

    r1 = client.post(f"/import/{x['branch']}/confirm",
                     json={"accepted_fact_ids": [f["fact_id"] for f in x["facts"]]})
    r2 = client.post(f"/import/{y['branch']}/confirm",
                     json={"accepted_fact_ids": [f["fact_id"] for f in y["facts"]]})
    assert r1.status_code == 200 and r2.status_code == 200
    assert not m.lib.conflicts("main", open_only=True), \
        "confirming two distinct documents produced a fake conflict on main"
    values = {v for _, v in _main_section_facts(m.lib)}
    assert values == {"doc X text.", "doc Y text."}, values
    # both documents survive as separate entities on main
    holders = {e["name"] for e in m.lib.entities()
               if any(f["entity_id"] == e["id"]
                      for f in m.lib.current_facts("main")
                      if f["predicate"].startswith("section_"))}
    assert len(holders) == 2, holders


# ------------------------------------------------------------------ 2
def test_failed_confirm_is_all_or_nothing(api):
    """A failure partway through confirm must leave main UNTOUCHED
    (not partially accepted), and a retry must then succeed cleanly."""
    m, client = api
    data = _upload(client, "multi.docx",
                   _docx_bytes("Multi", {"One": "first part text.",
                                         "Two": "second part text."}))
    ids = [f["fact_id"] for f in data["facts"]]
    lib = m.lib
    orig = lib.assert_fact
    calls = {"n": 0}
    def boom(*a, **k):
        if k.get("actor") == "import-review":
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("simulated mid-confirm failure")
        return orig(*a, **k)
    lib.assert_fact = boom
    r = client.post(f"/import/{data['branch']}/confirm",
                    json={"accepted_fact_ids": ids})
    assert r.status_code != 200
    assert _main_section_facts(lib) == [], \
        f"partial confirm leaked onto main: {_main_section_facts(lib)}"
    lib.assert_fact = orig
    r2 = client.post(f"/import/{data['branch']}/confirm",
                     json={"accepted_fact_ids": ids})
    assert r2.status_code == 200
    assert sorted(p for p, _ in _main_section_facts(lib)) == \
        ["section_1_one", "section_2_two"]
