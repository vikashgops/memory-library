"""Regression tests for branch and entity input validation (issue #1)."""

import pytest

from memorylib import (BranchExists, ManualClock, MemoryLibrary,
                       MemoryLibError, NotFound)


@pytest.fixture
def lib():
    library = MemoryLibrary(clock=ManualClock())
    src = library.add_source("budget", "Alpha: 40")
    library.assert_fact("Alpha", "budget", 40, valid_from="2026-03-01",
                        source_id=src, excerpt="Alpha: 40")
    return library


def test_create_branch_from_unknown_branch_raises(lib):
    with pytest.raises(NotFound):
        lib.create_branch("feature", from_branch="does-not-exist")
    assert "feature" not in lib.branches()


def test_create_branch_duplicate_still_raises_branch_exists(lib):
    lib.create_branch("feature")
    with pytest.raises(BranchExists):
        lib.create_branch("feature")


def test_merge_branch_unknown_source_raises(lib):
    with pytest.raises(NotFound):
        lib.merge_branch("does-not-exist")


def test_merge_branch_unknown_target_raises(lib):
    lib.create_branch("feature")
    with pytest.raises(NotFound):
        lib.merge_branch("feature", into="does-not-exist")


def test_merge_branch_happy_path_unchanged(lib):
    lib.create_branch("feature")
    src = lib.add_source("update", "Alpha: 55")
    lib.assert_fact("Alpha", "budget", 55, valid_from="2026-04-01",
                    source_id=src, excerpt="Alpha: 55", branch="feature")
    report = lib.merge_branch("feature")
    assert report["added"] or report["conflicts"]


def test_add_entity_rejects_blank_names(lib):
    for blank in ("", "   ", "\t\n"):
        with pytest.raises(MemoryLibError):
            lib.add_entity(blank)


def test_add_entity_strips_surrounding_whitespace(lib):
    padded = lib.add_entity("  Beta  ")
    assert lib.get_entity(padded)["name"] == "Beta"
    assert lib.add_entity("Beta") == padded
