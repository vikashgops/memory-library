"""Demo: documents become facts - but only with receipts.

Shows the extraction pipeline the same way a local LLM would use it:
an extractor proposes candidate facts, the library rejects any candidate
whose quote is not verbatim from the source, a human confirms the rest.

All incident data below is synthetic, invented for the demo.

Run:  python3 demo_extract.py
"""

from memorylib import ManualClock, MemoryLibrary
from memorylib.extract import (CandidateFact, RuleBasedExtractor,
                               confirm_facts, suggest_facts)

SERVICES = ["payments-api", "auth-service", "search-api"]


def banner(text):
    print("\n" + "=" * 66)
    print(text)
    print("=" * 66)


def main():
    lib = MemoryLibrary(clock=ManualClock("2026-11-10T09:00:00"))

    banner("1. An incident note enters as a source")
    note = lib.add_source(
        "Incident note, 2026-11-10 14:00",
        "payments-api error-rate: 4.2\n"
        "auth-service error-rate: 0.1\n"
        "search-api error-rate: 0.3")
    print("Stored source:", lib.get_source(note)["title"])

    banner("2. The extractor proposes candidates (nothing is stored yet)")
    result = suggest_facts(lib, note,
                           RuleBasedExtractor("2026-11-10T14:00:00"))
    for cand in result["accepted"]:
        print(f"  candidate: {cand.entity} / {cand.predicate} = {cand.value}"
              f'  <- "{cand.excerpt}"')
    print("Facts in memory so far:", len(lib.current_facts()))

    banner("3. A model hallucinating quotes gets caught")
    invented = CandidateFact("billing-worker", "error-rate", 99,
                             "2026-11-10T14:00:00",
                             "billing-worker error-rate: 99")
    from memorylib.extract import validate_candidates
    _, rejected = validate_candidates(
        lib.get_source(note)["content"], [invented])
    print(f"  rejected: {invented.entity} = {invented.value}")
    print(f"  reason: {rejected[0].rejected_reason}")

    banner("4. A human confirms; candidates become sourced facts")
    fact_ids = confirm_facts(lib, note, result["accepted"])
    print(f"  {len(fact_ids)} facts confirmed")
    total = lib.derive("sum_values", {
        "entities": SERVICES, "predicate": "error-rate"})
    print(f"  derived total error rate across services: {total['value']}%")
    print()
    print(lib.render_proof(total["id"]))


if __name__ == "__main__":
    main()
