"""Lexical search - labeled verbatim token matching, no semantics."""

import pytest

from memorylib import MemoryLibrary


@pytest.fixture
def lib():
    lib = MemoryLibrary(":memory:")
    src = lib.add_source("Sheet", "The payment service runs on port 8080.")
    lib.assert_fact("payment-api", "current_version", "v2.3", "2026-03-01",
                    source_id=src, excerpt="payment service")
    lib.assert_fact("payments-api", "current_version", "v9.9", "2026-03-01",
                    source_id=src, excerpt="payment service")
    return lib


def test_search_finds_facts_and_sources_by_tokens(lib):
    result = lib.search("payment current_version")
    entities = {f["entity"] for f in result["facts"]}
    assert entities == {"payment-api", "payments-api"}
    # sources match only when every token appears in their own text
    assert lib.search("payment 8080")["sources"][0]["title"] == "Sheet"


def test_search_requires_every_token(lib):
    assert lib.search("payment nonexistenttoken")["facts"] == []
    assert lib.search("port 8080")["sources"]


def test_search_is_verbatim_not_semantic(lib):
    # "payments" does not match the singular token "payment-api"? it does
    # contain the substring - but a truly different word must not match
    assert lib.search("refund")["facts"] == []
    assert lib.search("refund")["sources"] == []


def test_search_skips_deleted_sources(lib):
    src = lib.sources()[0]
    lib.delete_source(src["id"])
    assert lib.search("port 8080")["sources"] == []
