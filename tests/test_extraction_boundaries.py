"""Adversarial extraction: what the verbatim check does and does NOT prove.

The verbatim-substring check proves the quoted words exist in the source.
It does NOT prove the extracted claim is what the quote means. These tests
pin that boundary down so it is a documented behavior, not a surprise.
"""

from memorylib.extract import CandidateFact, validate_candidates

CONTENT = "Team Alpha budget: 40\nTeam Beta budget: 30"


def test_fabricated_quote_is_rejected():
    _, rejected = validate_candidates(CONTENT, [
        CandidateFact("Team Alpha", "budget", 40, "2026-03-01",
                      "the budget is forty lakhs")])
    assert len(rejected) == 1


def test_real_quote_with_wrong_value_passes_verbatim_check():
    """A candidate can quote real text and still misread it.

    The excerpt "Team Alpha budget: 40" is genuinely in the source, so the
    verbatim check accepts it - even though the value 999 contradicts the
    quote. Catching this is exactly why confirm_facts is a human decision,
    not an automatic step.
    """
    accepted, rejected = validate_candidates(CONTENT, [
        CandidateFact("Team Alpha", "budget", 999, "2026-03-01",
                      "Team Alpha budget: 40")])
    assert len(accepted) == 1 and not rejected
    # the accepted candidate carries its quote for the reviewer to compare
    assert accepted[0].excerpt == "Team Alpha budget: 40"
    assert accepted[0].value == 999  # visibly inconsistent -> human catches it


def test_real_quote_attributed_to_wrong_entity_passes_verbatim_check():
    """Same boundary, different failure: right words, wrong subject."""
    accepted, _ = validate_candidates(CONTENT, [
        CandidateFact("Team Beta", "budget", 40, "2026-03-01",
                      "Team Alpha budget: 40")])
    assert len(accepted) == 1
    # the quote names Alpha while the claim says Beta -> reviewer's catch


def test_truncated_quote_is_still_verbatim_and_accepted():
    accepted, _ = validate_candidates(CONTENT, [
        CandidateFact("Team Alpha", "budget", 40, "2026-03-01", "budget: 40")])
    assert len(accepted) == 1
