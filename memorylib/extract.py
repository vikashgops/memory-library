"""Turning documents into candidate facts - with receipts.

An extractor proposes facts from a source document. Proposals are always
*candidates*: nothing enters memory until ``confirm_facts`` is called, and
every candidate must quote an excerpt that is a verbatim substring of the
source content. An LLM can therefore never invent a citation - if the
words are not in the document, the candidate is rejected.

Two extractors ship here:

* ``OllamaExtractor``  - a local model through Ollama (free, offline).
* ``RuleBasedExtractor`` - deterministic patterns, used by tests, demos,
  and anyone without a model running.
"""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass, field

from .errors import MemoryLibError


@dataclass
class CandidateFact:
    entity: str
    predicate: str
    value: object
    valid_from: str
    excerpt: str
    valid_to: str | None = None
    confidence: str = "medium"     # informational only; never gates truth
    rejected_reason: str | None = field(default=None, compare=False)


class ExtractionError(MemoryLibError):
    pass


def validate_candidates(content: str, candidates: list[CandidateFact]):
    """Split candidates into (accepted, rejected) by excerpt verification."""
    accepted, rejected = [], []
    for cand in candidates:
        if cand.excerpt and cand.excerpt in content:
            accepted.append(cand)
        else:
            cand.rejected_reason = "excerpt is not a verbatim span of the source"
            rejected.append(cand)
    return accepted, rejected


def suggest_facts(library, source_id: str, extractor) -> dict:
    """Run an extractor over a stored source; returns accepted + rejected."""
    source = library.get_source(source_id)
    if source is None or source["deleted"]:
        raise ExtractionError(f"source {source_id} not available")
    candidates = extractor.extract(source["content"])
    accepted, rejected = validate_candidates(source["content"], candidates)
    return {"accepted": accepted, "rejected": rejected}


def confirm_facts(library, source_id: str, candidates: list[CandidateFact],
                  branch: str = "main") -> list[str]:
    """A human (or caller) approves candidates: they become real facts.

    Excerpts are re-verified against the source at confirmation time.
    """
    source = library.get_source(source_id)
    if source is None or source["deleted"]:
        raise ExtractionError(f"source {source_id} not available")
    accepted, rejected = validate_candidates(source["content"], candidates)
    if rejected:
        raise ExtractionError(
            f"{len(rejected)} candidate(s) quote text the source does not contain")
    fact_ids = []
    for cand in accepted:
        fact_ids.append(library.assert_fact(
            cand.entity, cand.predicate, cand.value, cand.valid_from,
            valid_to=cand.valid_to, source_id=source_id,
            excerpt=cand.excerpt, branch=branch))
    return fact_ids


# -- extractors ------------------------------------------------------------


class RuleBasedExtractor:
    """Deterministic extractor for lines like ``Alpha budget: 40``.

    Understands ``<entity> <predicate>: <number>`` lines. It exists so the
    full pipeline (suggest -> verify -> confirm) runs with no model at all.
    """

    # entity is greedy, predicate minimal: "Team Alpha budget: 40" parses as
    # entity "Team Alpha", predicate "budget" (the last word before the colon).
    LINE = re.compile(r"^\s*(?P<entity>[\w][\w\s()/-]*)\s"
                      r"(?P<predicate>[\w-]+)\s*:\s*(?P<value>-?\d+(?:\.\d+)?)\s*$")

    def __init__(self, valid_from: str):
        self.valid_from = valid_from

    def extract(self, content: str) -> list[CandidateFact]:
        """Extract ``Entity: predicate value`` lines into candidate facts.
        """
        out = []
        for line in content.splitlines():
            match = self.LINE.match(line)
            if not match:
                continue
            value = float(match["value"])
            if value.is_integer():
                value = int(value)
            out.append(CandidateFact(
                entity=match["entity"].strip(),
                predicate=match["predicate"].strip(),
                value=value,
                valid_from=self.valid_from,
                excerpt=line.strip()))
        return out


class OllamaExtractor:
    """Local LLM extraction through Ollama (http://localhost:11434).

    Fully offline and free; a 3B-class model is enough for candidate
    suggestions because the engine, not the model, decides truth.
    """

    PROMPT = """Extract facts from the document below as JSON.

Return ONLY a JSON array. Each item:
{{"entity": str, "predicate": str, "value": number|string,
  "valid_from": "YYYY-MM-DD", "excerpt": str}}

Rules:
- "excerpt" MUST be copied verbatim (exact characters) from the document.
- If a date is not stated for a fact, use {default_date}.

Document:
\"\"\"
{content}
\"\"\"
"""

    def __init__(self, model: str = "qwen3:4b", host: str = "http://localhost:11434",
                 default_date: str = "2026-01-01", timeout: int = 120):
        self.model = model
        self.host = host.rstrip("/")
        self.default_date = default_date
        self.timeout = timeout

    def available(self) -> bool:
        """Return True when the Ollama server answers on the configured host.
        """
        try:
            with urllib.request.urlopen(self.host + "/api/tags", timeout=5) as res:
                return res.status == 200
        except OSError:
            return False

    def extract(self, content: str) -> list[CandidateFact]:
        """Ask the local model for candidate facts and parse its JSON reply.

                Raises ExtractionError when the server is unreachable, times out
                or returns unparseable JSON - callers can then fall back to the
                rule-based extractor.
        """
        request = urllib.request.Request(
            self.host + "/api/generate",
            data=json.dumps({
                "model": self.model,
                "prompt": self.PROMPT.format(content=content,
                                             default_date=self.default_date),
                "format": "json",
                "stream": False,
            }).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as res:
                body = json.loads(res.read())
        except OSError as exc:
            raise ExtractionError(f"Ollama not reachable at {self.host}: {exc}")
        try:
            items = json.loads(body["response"])
        except (KeyError, json.JSONDecodeError) as exc:
            raise ExtractionError(f"model returned unparseable output: {exc}")
        return [CandidateFact(
            entity=str(item["entity"]), predicate=str(item["predicate"]),
            value=item["value"], valid_from=str(item.get("valid_from")
                                                or self.default_date),
            excerpt=str(item.get("excerpt", ""))) for item in items]
