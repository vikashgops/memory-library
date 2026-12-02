"""Regression tests for the v9.1 review findings (verbatim excerpts,
source growth on unchanged re-import, same-title collision, atomic
failure). Adapted from the independent reviewer's repro file; these
must keep passing.
"""
import sys
from pathlib import Path

import pytest


from memorylib import MemoryLibrary                      # noqa: E402
from memorylib.errors import MemoryLibError              # noqa: E402
from memorylib.importers import import_pdf, import_docx, _store_parts  # noqa: E402

FIXTURES = Path.cwd() / "tests" / "fixtures"


def _make_docx(path: Path, title: str, sections: dict[str, list[str]]) -> None:
    import docx
    d = docx.Document()
    d.core_properties.title = title
    for head, paras in sections.items():
        d.add_heading(head, level=1)
        for p in paras:
            d.add_paragraph(p)
    d.save(str(path))


# ---------------------------------------------------------------- A
def test_a_docx_multiparagraph_section_imports(tmp_path):
    """A section of two ordinary paragraphs must import. v9.1 raises
    MemoryLibError 'excerpt must be a verbatim span' because _excerpt()
    collapses whitespace while the engine requires a verbatim span."""
    lib = MemoryLibrary()
    docx_path = tmp_path / "guide.docx"
    _make_docx(docx_path, "Guide", {
        "Intro": ["Short first paragraph.",
                  "A second paragraph that continues the thought."]})
    before = len(lib.sources())
    try:
        import_docx(lib, docx_path)
    except MemoryLibError as e:
        orphan_sources = len(lib.sources()) - before
        pytest.fail(f"import crashed: {e}; orphan sources left: {orphan_sources}")
    assert lib.value_of("Guide", "section_1_intro")["status"] == "value"


def test_a_wrapped_pdf_page_text_imports():
    """pypdf yields page text with \\n at line wraps. Feed _store_parts the
    shape a wrapped page produces: a line break inside the first 160 chars.
    v9.1 raises the same verbatim error. (Unit-level stand-in for a real
    wrapped PDF; DOCX case above proves the end-to-end path.)"""
    lib = MemoryLibrary()
    wrapped = ("Release notes for the payments service. The deploy pipeline "
               "now requires a canary stage before full rollout.\n"
               "Contact the on-call team with questions.")
    assert "\n" in wrapped[:160]
    try:
        _store_parts(lib, "notes", [("page_1", "notes page 1", wrapped)],
                     "main", "pdf-importer")
    except MemoryLibError as e:
        pytest.fail(f"wrapped page text crashed import: {e}")


# ---------------------------------------------------------------- B
def test_b_reimport_unchanged_adds_no_sources(tmp_path):
    """Re-importing an unchanged document must be a full no-op. v9.1 grows
    the sources table (+3 for sample.pdf) because add_source runs before
    the unchanged check. Connectors fixed this exact wart in v2."""
    lib = MemoryLibrary()
    import_pdf(lib, FIXTURES / "sample.pdf")
    n_facts = len(lib.current_facts("main"))
    n_sources = len(lib.sources())
    report = import_pdf(lib, FIXTURES / "sample.pdf")
    assert report["new"] == [] and report["unchanged"] >= 1
    assert len(lib.current_facts("main")) == n_facts
    assert len(lib.sources()) == n_sources, (
        f"sources grew {n_sources} -> {len(lib.sources())} on unchanged re-import")


# ---------------------------------------------------------------- C
def test_c_same_title_documents_do_not_collide(tmp_path):
    """Two DIFFERENT documents titled 'Guide' must not share one entity.
    v9.1 keys the entity on the embedded title alone, so importing the
    second document retracts the first document's facts."""
    lib = MemoryLibrary()
    one = tmp_path / "one.docx"
    two = tmp_path / "two.docx"
    _make_docx(one, "Guide", {"Alpha": ["Document one's only section."]})
    _make_docx(two, "Guide", {"Beta": ["Document two's only section."]})
    import_docx(lib, one)
    assert lib.value_of("Guide", "section_1_alpha")["status"] == "value"
    second = import_docx(lib, two)
    assert lib.value_of("Guide", "section_1_alpha")["status"] == "value", (
        "importing a different same-title document retracted document one's facts")
    # the second document is a distinct document, not a silent merge: it
    # lives under its own disambiguated entity (v9.3 semantics - the
    # original shared-entity assertion here was a minimum regression bar,
    # superseded because it conflated distinct documents)
    assert second["entity"] != "Guide"
    assert lib.value_of(second["entity"], "section_1_beta")["status"] == "value"
