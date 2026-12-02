"""Extraction pipeline: candidates are proposed, verified, confirmed."""

import pytest

from memorylib.extract import (CandidateFact, ExtractionError,
                               RuleBasedExtractor, confirm_facts,
                               suggest_facts, validate_candidates)


@pytest.fixture
def sourced(lib):
    source_id = lib.add_source(
        "Q1 sheet",
        "Team Alpha budget: 40\nTeam Beta budget: 30\nNotes: preliminary")
    return lib, source_id


def test_rule_based_extractor_parses_lines(sourced):
    lib, source_id = sourced
    result = suggest_facts(lib, source_id, RuleBasedExtractor("2026-03-01"))
    accepted = result["accepted"]
    assert len(accepted) == 2                       # "Notes:" line is skipped
    assert accepted[0].entity == "Team Alpha"
    assert accepted[0].value == 40
    assert accepted[0].excerpt == "Team Alpha budget: 40"


def test_candidates_do_not_become_facts_until_confirmed(sourced):
    lib, source_id = sourced
    suggest_facts(lib, source_id, RuleBasedExtractor("2026-03-01"))
    assert lib.current_facts() == []                # nothing leaked into memory


def test_confirm_turns_candidates_into_sourced_facts(sourced):
    lib, source_id = sourced
    result = suggest_facts(lib, source_id, RuleBasedExtractor("2026-03-01"))
    fact_ids = confirm_facts(lib, source_id, result["accepted"])
    assert len(fact_ids) == 2
    assert lib.value_of("Team Alpha", "budget")["value"] == 40
    proof = lib.proof_fact(fact_ids[0])
    assert proof["source"]["title"] == "Q1 sheet"
    assert proof["source"]["excerpt"] == "Team Alpha budget: 40"


def test_invented_excerpts_are_rejected(lib):
    content = "Team Alpha budget: 40"
    accepted, rejected = validate_candidates(content, [
        CandidateFact("Team Alpha", "budget", 40, "2026-03-01",
                      "Team Alpha budget: 40"),
        CandidateFact("Team Alpha", "budget", 999, "2026-03-01",
                      "the budget is definitely 999"),   # hallucinated quote
    ])
    assert len(accepted) == 1 and len(rejected) == 1
    assert "verbatim" in rejected[0].rejected_reason


def test_confirm_refuses_a_batch_with_invented_excerpts(sourced):
    lib, source_id = sourced
    bad = [CandidateFact("Team Alpha", "budget", 40, "2026-03-01",
                         "text that is not in the source")]
    with pytest.raises(ExtractionError):
        confirm_facts(lib, source_id, bad)
    assert lib.current_facts() == []


def test_extraction_on_a_deleted_source_fails(sourced):
    lib, source_id = sourced
    lib.delete_source(source_id)
    with pytest.raises(ExtractionError):
        suggest_facts(lib, source_id, RuleBasedExtractor("2026-03-01"))


class _HallucinatingExtractor:
    """Pretends to be an LLM that makes up both facts and quotes."""

    def extract(self, content):
        return [CandidateFact("Team Gamma", "budget", 25, "2026-03-01",
                              "Team Gamma budget: 25")]


def test_hallucinated_candidates_never_reach_memory(sourced):
    lib, source_id = sourced
    result = suggest_facts(lib, source_id, _HallucinatingExtractor())
    assert result["accepted"] == []
    assert len(result["rejected"]) == 1
