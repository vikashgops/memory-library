"""Importer tests - real file parsing against committed fixtures.

tests/fixtures/sample.pdf and sample_v2.pdf were generated with
reportlab (3 pages, only page 2's port number differs); the DOCX is
built in-test with python-docx. No network, no external files.
"""

import pytest

from memorylib import MemoryLibrary
from memorylib.importers import import_document, import_docx, import_pdf

FIXTURES = __import__("pathlib").Path(__file__).parent / "fixtures"


@pytest.fixture
def lib():
    return MemoryLibrary(":memory:")


@pytest.fixture
def docx_path(tmp_path):
    import docx

    doc = docx.Document()
    doc.core_properties.title = "Runbook"
    doc.add_heading("Overview", level=1)
    doc.add_paragraph("The payment service handles card charges.")
    doc.add_heading("Rollback", level=1)
    doc.add_paragraph("Revert the deploy and drain the queue.")
    path = tmp_path / "runbook.docx"
    doc.save(str(path))
    return path


def test_pdf_import_creates_per_page_sources_and_facts(lib):
    report = import_pdf(lib, FIXTURES / "sample.pdf")
    assert report["parts"] == 3
    assert len(report["new"]) == 3

    entity = report["entity"]
    assert entity.startswith("Payment Rollout Notes")
    current = lib.value_of(entity, "page_2")
    assert current["status"] == "value"
    assert "port 8080" in current["value"]

    fact = lib.get_fact(current["fact_id"])
    source = lib.get_source(fact["source_id"])
    assert "page 2" in source["title"]
    # evidence is a verbatim span of the page's own source
    assert fact["excerpt"] in source["content"]


def test_pdf_reimport_is_idempotent(lib):
    import_pdf(lib, FIXTURES / "sample.pdf")
    again = import_pdf(lib, FIXTURES / "sample.pdf")
    assert again["new"] == [] and again["corrected"] == []
    assert again["unchanged"] == 3


def test_pdf_reimport_after_edit_corrects_only_the_changed_page(lib):
    first = import_pdf(lib, FIXTURES / "sample.pdf")
    edited = import_pdf(lib, FIXTURES / "sample_v2.pdf",
                        entity=first["entity"])
    assert edited["corrected"] == ["page_2"]
    assert edited["unchanged"] == 2

    current = lib.value_of(first["entity"], "page_2")
    assert "port 8443" in current["value"]
    history = lib.fact_history(first["entity"], "page_2")
    values = [h["value"] for h in history]
    assert any("8080" in v for v in values)
    assert any("8443" in v for v in values)
    # both versions trace to their own page source
    assert len({h["source_id"] for h in history}) == 2


def test_docx_import_groups_paragraphs_by_heading(lib, docx_path):
    report = import_docx(lib, docx_path)
    assert report["parts"] == 2
    entity = report["entity"]
    assert entity.startswith("Runbook")
    overview = lib.value_of(entity, "section_1_overview")
    assert "card charges" in overview["value"]
    rollback = lib.value_of(entity, "section_2_rollback")
    assert "drain the queue" in rollback["value"]


def test_import_dispatches_on_extension_and_rejects_unknown(lib, docx_path):
    report = import_document(lib, docx_path)
    assert report["parts"] == 2
    with pytest.raises(ValueError, match="unsupported file type"):
        import_document(lib, FIXTURES / "nope.txt")


def test_import_on_staging_branch_then_confirm_merges(lib, docx_path):
    lib.create_branch("import-runbook")
    report = import_docx(lib, docx_path, branch="import-runbook")
    # nothing on main yet: the review gate is the merge
    assert lib.value_of(report["entity"], "section_1_overview")["status"] == "unknown"
    staged = lib.value_of(report["entity"], "section_1_overview",
                          branch="import-runbook")
    assert staged["status"] == "value"

    merge = lib.merge_branch("import-runbook")
    assert merge["added"]
    merged = lib.value_of(report["entity"], "section_1_overview")
    assert merged["status"] == "value"
    assert "card charges" in merged["value"]


def test_reimport_retracts_parts_removed_from_the_document(lib, tmp_path):
    import docx

    doc = docx.Document()
    doc.core_properties.title = "Runbook"
    doc.add_heading("Keep", level=1)
    doc.add_paragraph("Stays.")
    doc.add_heading("Drop", level=1)
    doc.add_paragraph("Goes away in v2.")
    v1 = tmp_path / "runbook.docx"
    doc.save(str(v1))
    first = import_docx(lib, v1)

    doc2 = docx.Document()
    doc2.core_properties.title = "Runbook"
    doc2.add_heading("Keep", level=1)
    doc2.add_paragraph("Stays.")
    v2 = tmp_path / "runbook2.docx"
    doc2.save(str(v2))
    again = import_docx(lib, v2, entity=first["entity"])

    assert again["retracted"] == ["section_2_drop"]
    assert lib.value_of(first["entity"], "section_2_drop")["status"] == "unknown"
    # retraction, not disappearance: the belief history survives
    history = lib.fact_history(first["entity"], "section_2_drop")
    assert history and all(h["status"] == "retracted" for h in history)
