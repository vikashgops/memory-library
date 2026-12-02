"""Regression tests for the v9.3 identity/atomicity repair, adapted from
the reviewer's acceptance probes (run against this package on 2026-11-12):

1. Distinct documents that happen to share a title AND a heading must NOT
   become revisions of each other by default. Each document gets a stable
   per-document identity; only an explicit continuation (entity=) merges.
2. Branch isolation: a staged (never-confirmed) import must not claim a
   title or otherwise affect imports to main.
3. Mid-store failure must be atomic: a failed import leaves zero partial
   writes, and a failed RE-import must leave the previous version intact
   (no retractions without replacements).

Run from the package root:  python3 -m pytest <this file> -v
These tests encode the REQUIRED behavior; several fail on v9.2 by design.
"""
import json
from pathlib import Path

import pytest

from memorylib import MemoryLibrary
from memorylib.importers import import_docx, extract_docx, store_import


def _make_docx(path: Path, title: str | None, sections: dict[str, list[str]]) -> None:
    import docx
    d = docx.Document()
    if title is not None:
        d.core_properties.title = title
    for head, paras in sections.items():
        d.add_heading(head, level=1)
        for p in paras:
            d.add_paragraph(p)
    d.save(str(path))


def _section_values(lib, branch="main"):
    """entity name -> {section predicate: value}, bookkeeping excluded."""
    names = {e["id"]: e["name"] for e in lib.entities()}
    out: dict[str, dict] = {}
    for f in lib.current_facts(branch):
        if f["predicate"].startswith(("section_", "page_")):
            out.setdefault(names[f["entity_id"]], {})[f["predicate"]] = json.loads(f["value"])
    return out


# ------------------------------------------------------------------ 1
def test_same_title_same_heading_distinct_docs_do_not_merge(tmp_path):
    """Two genuinely different documents titled 'Guide' with a heading
    'Intro' must keep separate identities: two entities, each holding its
    own text, no correction/retraction across them. Revision semantics are
    only acceptable after an explicit entity= continuation."""
    a = tmp_path / "a.docx"
    b = tmp_path / "b.docx"
    _make_docx(a, "Guide", {"Intro": ["Alpha original text here."]})
    _make_docx(b, "Guide", {"Intro": ["Beta replacement text, different doc."]})
    lib = MemoryLibrary()
    rA = import_docx(lib, a)
    rB = import_docx(lib, b)
    assert not rB["corrected"], f"doc B silently revised doc A: {rB['corrected']}"
    assert not rB["retracted"], f"doc B retracted doc A parts: {rB['retracted']}"
    holders = _section_values(lib)
    assert len(holders) == 2, f"expected 2 document entities, got {holders}"
    values = {v["section_1_intro"] for v in holders.values()}
    assert values == {"Alpha original text here.",
                      "Beta replacement text, different doc."}, values


def test_explicit_continuation_merges_by_choice(tmp_path):
    """entity= remains the one way to continue a document across files."""
    one = tmp_path / "one.docx"
    two = tmp_path / "two.docx"
    _make_docx(one, "Guide", {"Intro": ["version one text."]})
    _make_docx(two, "Guide", {"Intro": ["version two text."]})
    lib = MemoryLibrary()
    import_docx(lib, one)
    r = import_docx(lib, two, entity="Guide")
    holders = _section_values(lib)
    assert len(holders) == 1
    assert holders["Guide"]["section_1_intro"] == "version two text."
    assert r["corrected"] == ["section_1_intro"] or r["new"], r


# ------------------------------------------------------------------ 2
def test_staging_branch_does_not_claim_identity(tmp_path):
    """A document staged on an import-* branch and never confirmed must not
    affect a later import of a different same-title document to main: no
    revision semantics against an unaccepted document, no entity sharing."""
    d = tmp_path / "d.docx"
    e = tmp_path / "e.docx"
    _make_docx(d, "Shared", {"S": ["staged text, never confirmed."]})
    _make_docx(e, "Shared", {"S": ["other document, imported to main."]})
    lib = MemoryLibrary()
    lib.create_branch("import-x")
    import_docx(lib, d, branch="import-x")
    rE = import_docx(lib, e)  # to main
    assert not rE["corrected"] and not rE["retracted"], rE
    main_holders = _section_values(lib, "main")
    assert len(main_holders) == 1, f"main leaked staging identity: {main_holders}"
    assert list(main_holders.values())[0]["section_1_s"] == \
        "other document, imported to main."
    # and main must not contain the staged document's content
    assert "staged text, never confirmed." not in {
        v for h in main_holders.values() for v in h.values()}


# ------------------------------------------------------------------ 3
def test_midstore_failure_writes_nothing(tmp_path):
    """A failure partway through storing must roll back: zero facts, zero
    sources, zero bookkeeping left behind."""
    c = tmp_path / "c.docx"
    _make_docx(c, "C", {"One": ["part one text."], "Two": ["part two text."]})
    lib = MemoryLibrary()
    _, parts = extract_docx(c)
    orig = lib.add_source
    calls = {"n": 0}
    def boom(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated mid-store failure")
        return orig(*a, **k)
    lib.add_source = boom
    with pytest.raises(RuntimeError):
        store_import(lib, c, "C", parts)
    assert lib.current_facts("main") == [], "partial facts survived rollback"
    assert lib.sources() == [], "partial sources survived rollback"


def test_failed_reimport_preserves_previous_version(tmp_path):
    """A failed re-import must not retract the old version: previous facts
    stay active with their sources, nothing new is written."""
    c = tmp_path / "c.docx"
    _make_docx(c, "C", {"One": ["part one text."], "Two": ["part two text."]})
    lib = MemoryLibrary()
    import_docx(lib, c)
    before_facts = {f["predicate"]: json.loads(f["value"]) for f in lib.current_facts("main")}
    before_sources = len(lib.sources())
    _make_docx(c, "C", {"One": ["part one text, edited."],
                        "Two": ["part two text, edited."]})
    _, parts = extract_docx(c)
    orig = lib.correct_fact
    calls = {"n": 0}
    def boom(*a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated mid-store failure on re-import")
        return orig(*a, **k)
    lib.correct_fact = boom
    with pytest.raises(RuntimeError):
        store_import(lib, c, "C", parts)
    after_facts = {f["predicate"]: json.loads(f["value"]) for f in lib.current_facts("main")}
    assert after_facts == before_facts, (
        f"previous version damaged by failed re-import: {before_facts} -> {after_facts}")
    assert len(lib.sources()) == before_sources


def test_reordered_sections_keep_their_lineage(tmp_path):
    """Reordering sections must NOT retract and re-add them: lineage is
    keyed on the heading slug, so a reordered unchanged section is a
    no-op and its version history survives."""
    r = tmp_path / "r.docx"
    _make_docx(r, "Runbook", {"Alpha": ["alpha body."],
                              "Beta": ["beta body."]})
    lib = MemoryLibrary()
    import_docx(lib, r)
    first = {f["predicate"]: f["id"] for f in lib.current_facts("main")
             if f["predicate"].startswith("section_")}
    _make_docx(r, "Runbook", {"Beta": ["beta body."],
                              "Alpha": ["alpha body."]})
    report = import_docx(lib, r)
    assert report["retracted"] == [] and report["new"] == []
    assert report["unchanged"] == 2
    second = {f["predicate"]: f["id"] for f in lib.current_facts("main")
              if f["predicate"].startswith("section_")}
    assert second == first  # same predicates AND same fact ids
