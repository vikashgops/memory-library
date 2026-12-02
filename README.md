# Memory Library

A version-controlled reasoning database: a reusable Python library where
applications store evidence, query facts, and always know **why** an answer
exists - and **which answers break** when a fact changes.

Apps put evidence in. The library keeps two clocks on every fact, tracks
what every conclusion rests on, refuses to decide when sources disagree,
lets two people edit in branches and merge with real conflict handling,
undoes mistaken entity merges, scrubs deleted private content out of every
corner (including the event log), and can replay its entire history.

See **SETUP-MAC.md** for Mac setup and **CAPABILITY-MATRIX.md** for the
honest tested/not-tested/absent inventory.

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![tests: 234 passing](https://img.shields.io/badge/tests-234%20passing-brightgreen)
![core dependencies: zero](https://img.shields.io/badge/core%20dependencies-zero-brightgreen)
![license: MIT](https://img.shields.io/badge/license-MIT-green)

## The problem

AI agents and apps remember things, then the world changes and the memory
lies. A fact stored last month is served as true today. Nobody can say
where an answer came from, two updates disagree and one silently wins, and
deleting a source leaves its conclusions behind.

Memory Library treats memory like Git treats code: every fact carries its
evidence and two clocks (when it was true, when the library learned it),
disagreements become explicit conflicts instead of silent overwrites,
conclusions know what they rest on and break loudly when that changes, and
the whole history can be replayed and audited.

![Memory Library demo UI](docs/screenshot-desktop.png)

*The local demo UI, seeded with real public data (GitHub Status incidents
and the USGS earthquake feed): 823 facts, 232 sources, derived conclusions
with proofs, and a live integrity badge.*

## Architecture

![Architecture](docs/architecture.svg)

The core engine (`memorylib/`) is **pure Python 3.10+ standard library** -
no dependencies, one SQLite file, append-only event log. The FastAPI app,
chat UI, connectors and importers are a thin layer on top.

## Quickstart

No services, no build step, Python 3.10+ only:

```bash
python3 demo.py        # the full narrated story, end to end
```

Run the tests:

```bash
pip install -r requirements.txt
python3 -m pytest tests/ -q          # 234 passed, 3 skipped (the skips are optional Playwright UI tests)
ML_SCALE=big python3 -m pytest tests/test_scale.py tests/test_stateful.py   # 50k-fact tier + 36k-operation random-walk audit (~2 min)
```

The scale suite (tests/test_scale.py) hammers the engine with 10,000-fact
ingest, deep correction chains, dozens of branch merges, conflict clusters
and full replay snapshot-equality. Ingest stays linear: 10k facts land in
well under a second on a CI sandbox.

Run the API + demo chat UI:

```bash
# load real public data (GitHub Status + USGS, recorded fixtures, works offline)
python3 demo_real.py --db memory.db \
  --file memorylib/connectors/fixtures/usgs_all_day_2026-11-11T2030Z.json \
  --incident-file memorylib/connectors/fixtures/github_incidents_2026-11-11T2053Z.json
uvicorn api.main:app --reload
# then open http://127.0.0.1:8000/
```

## Dry runs and self-audit (v11)

```python
report = lib.what_if("delete_source", source_id)   # also purge_source, retract_fact
report["conclusions_changed"]   # before/after for every conclusion that would break
lib.check_integrity()           # [] when healthy, else readable violations
```

`what_if` replays the event log into a throwaway copy, runs the REAL
operation there and diffs the two worlds, so the preview cannot drift from
what the operation actually does. The real store is never touched. In the
demo UI it is the "What if?" panel; `GET /what-if` and `GET /integrity`
expose both over HTTP, and the stats strip shows a live integrity badge.

`check_integrity` audits: SQLite's own integrity check, a contiguous and
time-ordered event log, every cited excerpt still verbatim in its source,
deleted sources leaving no content behind, every conclusion's supports
existing (and valid conclusions resting only on live facts), at most one
open conflict per disagreement, and full replay equality.

## The ideas

### 1. Two clocks on every fact

Every fact carries **valid time** (when it was true in the world) and
**recorded time** (when the system learned it). These are different
questions:

```python
lib.value_of("payments-api", "status")                    # what is its status?
lib.value_of("payments-api", "status",
             valid_at="2026-11-10T10:00:00")               # what was it at 10:00?
lib.knowledge_at("2026-11-10T13:00:00",
                 entity="payments-api", predicate="status")  # what did we KNOW at 13:00?
```

Corrections never overwrite: the old version is closed
(`superseded_at` set) and a new version opens. The past stays answerable.

### 2. Dependency engine

Conclusions are computed by registered **rules** (`fn(view, params) ->
value`). While a rule runs, the `ReadView` records every fact and
conclusion it touches as a **support**. When a fact is corrected,
retracted, or its source deleted, only the conclusions resting on it are
recomputed - cascading through chained conclusions:

```python
total = lib.derive("sum_values",
                   {"entities": SERVICES, "predicate": "error-rate"})
lib.correct_fact(payments_fact, 4.8)   # -> total recomputes automatically
lib.retract_fact(auth_fact)            # -> total becomes invalid (evidence gone)
```

One question, one conclusion: deriving with the same rule and params
again (list order ignored) returns the SAME conclusion, recomputed
against current facts - not a duplicate that would recompute in
lockstep. List params are treated as unordered because every built-in
rule is set-like (sum/avg/min/max/count over an entity set,
entity+predicate for latest_value). A custom rule whose list params
are order-MEANINGFUL is not supported by this matching - two
derivations differing only in list order would collapse into one
question. Keep order out of such a rule's params (or encode it in a
scalar param) so each distinct question stays distinct.

Rules signal trouble with exceptions: `InsufficientEvidence` (missing
facts) makes the conclusion `invalid`; `ConflictedValue` makes it
`conflicted`. Invalid conclusions stay in the database for audit but are
excluded from answers; a later fact can revive them.

### 3. Conflicts are returned, never decided

Two equally valid sources disagree? The system does not average, pick the
newest, or invent a decision:

```python
lib.value_of("payments-api", "current_version")
# {"status": "conflict", "candidates": [{value: "2.14.0", source: deploy log},
#                                      {value: "2.14.2", source: status page}]}
```

An open **conflict record** tracks the disagreeing facts. Any conclusion
resting on contested facts becomes `conflicted`. A human resolves:

```python
lib.resolve_conflict(conflict_id, keep_fact_id=...)
```

Conflicts also auto-resolve when the underlying facts start agreeing
again (e.g. after a correction).

### 4. Branches and merges

```python
lib.create_branch("deploy-feed")         # copies current facts + conclusions
lib.correct_fact(feed_fact, "2.14.0")      # the feed's observation lands there
report = lib.merge_branch("deploy-feed")   # agreements absorbed, disagreements
                                           # become open conflicts - no overwrite
```

### 5. Entity merge with real undo

An alerting bot writes to "payment-api" (no 's') while everything else
says "payments-api":

```python
lib.merge_entities("payment-api", "payments-api")   # facts move to survivor
lib.split_entity("payment-api", "payments-api")     # undo: facts move back
```

The merge event remembers exactly which facts moved, so the split restores
precisely those - facts written *during* the merge stay with the survivor
(the system can't know which person was meant, and says so).

### 6. Two kinds of deletion: retraction vs purge

**Retraction** (`delete_source`) says "we no longer trust this document":

```python
lib.delete_source(source_id)
```

- the source's content and title are scrubbed, in the tables and in the
  event log itself (replay can never bring the text back)
- excerpts quoting it are removed from every fact - including quotes held
  by facts of OTHER sources that their own source cannot account for
- facts resting on it are retracted, so dependent conclusions drop
- **belief history is kept on purpose**: the fact values stay queryable
  through time travel (`knowledge_at`), because "what did we believe on
  Tuesday?" must keep answering truthfully

**Purge** (`purge_source`) is the irreversible privacy operation:

```python
lib.purge_source(source_id)
```

- everything above, PLUS: the source-derived facts (values included),
  their transitively dependent conclusions (including ones that merely
  NAME an orphaned entity in their params), orphaned entities and the
  affected conflicts are DELETED from the tables and rewritten out of the
  event log - no time travel, no replay, no recovery
- historical events of a SURVIVING conclusion that were computed from
  purged lineage are deleted too; its clean states stay, and its history
  resumes at the earliest clean state
- merged-AWAY entities whose merge moved only purged facts are purged
  with their merge event (a name like "payment-api" in
  "payment-api -> payments-api" cannot linger once everything it
  stood for is gone); a fixpoint sweep
  frees the survivor too when that alias was its only tie
- a single `source.purged` marker event is the only trace it happened
- facts with independent support from other sources survive untouched,
  and so does an entity whose merge moved at least one independently
  supported fact - the alias stays real, undoable history
- scoped limitation, by design: an alias whose merge moved NO facts is
  not tied to any source, so no purge claims it

Both are scrubbed provenance-aware (keyed on ids and structured support
lists, never raw string replacement), so an unrelated source holding
identical text - or an unrelated entity whose name merely CONTAINS the
purged name ("pay" vs "payments-api") - survives untouched, and replay stays
snapshot-equal. All pinned by `tests/test_purge.py`,
`tests/test_review_fixes.py` and `tests/test_hardening.py` with uniquely
identifiable private values.

**What purge does not cover**: purge is a logical removal inside the
database file, followed by a best-effort VACUUM (with
`PRAGMA secure_delete=ON`) so freed pages don't keep the bytes. It is
NOT a forensic secure erase: backups, exported copies, zips you already
sent someone, and OS/disk-level remnants are outside its reach.

Every multi-step operation (corrections with their cascades, deletions,
purges, merges) runs as ONE transaction: a crash or exception mid-way
rolls the whole operation back, so the log never holds an event whose
effects were not applied.

### 7. Document extraction with receipts (optional, local)

An extractor proposes **candidate** facts from a source document. Nothing
enters memory until confirmed, and every candidate must quote an excerpt
that is a *verbatim substring* of the source - so a model can never invent
a citation:

```python
from memorylib.extract import RuleBasedExtractor, OllamaExtractor
from memorylib.extract import suggest_facts, confirm_facts

src = lib.add_source("Incident note",
                     "payments-api error-rate: 4.2\nauth-service error-rate: 0.1")
result = suggest_facts(lib, src, RuleBasedExtractor("2026-11-10T14:00:00"))
# or OllamaExtractor(model="qwen3:4b") for a free local LLM
confirm_facts(lib, src, result["accepted"])   # human-approved -> real facts
```

`OllamaExtractor` talks to a local Ollama install (no API bill, works
offline, a 3B-class model is fine) - it only *suggests*; truth and proofs
still come from the engine.

**The verification boundary, honestly:** the verbatim check proves the
quoted words exist in the source. It does not prove the extracted claim is
what those words mean - a model can quote "payments-api error-rate: 4.2"
while claiming the value is 42 or the entity is auth-service, and the
quote check
alone accepts that (pinned down in `tests/test_extraction_boundaries.py`).
That is why `confirm_facts` is a separate, human decision: the reviewer
sees each claim next to its quote before anything becomes a fact.

### 8. Real public data connectors (optional, free, no API key)

Two connectors load **real public feeds** with full provenance
(`memorylib/connectors/`):

- **USGS earthquakes** (public domain US government data) - one source per
  event per revision; USGS's routine magnitude/place/depth revisions
  become real corrections with real evidence. Identity is the stable
  event ID; a revised place corrects the `place` fact instead of
  forking the entity.
- **GitHub Status incidents** - each incident update becomes a fact with
  its own valid window (`investigating` 20:22 - 20:26, `monitoring`
  20:26 - 20:26:23, `resolved` ...), so "what was the status at 20:25?"
  stays answerable and sequential statuses are a timeline, never a
  fake conflict. Updates are keyed by their stable provider id, so a
  provider-side edit reconciles in place instead of forking.

Fetching is bounded: https only, per-provider host allowlist checked
again after redirects, 10 MB body cap, explicit timeouts
(`connectors/_fetch.py`). Re-ingesting unchanged data adds nothing -
no new facts, no new sources. `demo_real.py` runs both against the
live feeds or a saved JSON file (`--file`).

### 9. Document import with human review (PDF/DOCX)

Real files import as **one source per part** - per PDF page, per DOCX
heading section - each holding the raw extracted text verbatim:

```python
from memorylib.importers import import_document
lib.create_branch("import-runbook")
report = import_document(lib, "runbook.docx", branch="import-runbook")
```

Over HTTP the review gate is explicit: `POST /import` only stages onto
an `import-*` branch; `POST /import/{branch}/confirm` asserts exactly
the `accepted_fact_ids` the reviewer chose - unaccepted candidates
never touch main, changed values are flagged with the current value,
and disagreements surface as open conflicts. The gate is scoped by a
stored manifest of the import's own fact ids (a staging branch
inherits a copy of every current main fact at fork, and those
inherited copies are NOT part of the proposal): the review panel
lists exactly what this import staged, and confirming any other id -
an inherited branch copy, a main-side fact, anything - refuses the
whole batch before any write. The manifest lives in the database, so
the boundary survives a server restart. A parse or validation
failure writes nothing: the file is fully parsed and every excerpt
validated BEFORE the staging branch is created, so a failed upload
leaves no partial import and no stray branch. Excerpts are raw
verbatim spans of the part text (never whitespace-normalized), so
multi-paragraph sections and line-wrapped pages import cleanly.

Document identity: one entity per DOCUMENT. A document is its title
(or filename stem) plus the path it was imported from, recorded as
bookkeeping facts (``document_path``, ``document_parts_*`` - kept out
of ``/facts`` and the review candidates, since they are provenance
metadata, not knowledge). A different path under an already-taken
title is a DIFFERENT document, never a silent merge: it gets a
deterministic disambiguated entity (``Title (filename)``) and the
import report's ``identity_note`` - shown in the review UI - says
what happened, so two same-title documents can never overwrite or
retract each other's sections, even when their headings match.
Identity scope: an import to main answers to main alone (a staged,
unconfirmed import never claims a title there), while a staged import
also disambiguates against every other staging branch's identity
claims, so two staged same-title documents stay two documents when
both are confirmed. Confirming revalidates identity against main and
anchors the bookkeeping there - if main anchored a different document
under the staged name meanwhile, the confirmed document is
disambiguated (reported in the response's ``identity_notes``), never
conflated - and the whole confirm batch (content + bookkeeping) is
ONE transaction: a mid-confirm failure leaves main untouched and a
retry confirms cleanly. Re-importing the same path corrects only the parts whose text
changed (each version cites its own page/section source), retracts
only that path's removed parts with the reason recorded, and adds NO
new sources for unchanged parts. Section lineage keys on the heading
slug, not the section number, so reordering sections is a no-op that
preserves each section's version history; renaming a heading reads
as remove + add. PDF pages are positional by nature (page 3 is page
3). An intentional edit under a new filename continues the original
document when you pass ``entity=`` explicitly (the UI has a "same
document as" field); then the retraction scope is the whole
document. The whole store runs in ONE transaction: a failure at any
point rolls back facts, sources, retractions and bookkeeping
together, so a failed re-import leaves the previous version fully
intact. Uploads are size-capped (25 MB), magic-byte checked and
stored under a sanitized name. Extraction is plain text only:
layout, images and tables are not recovered, and candidates are raw
page/section text, not semantic extraction.

### 10. Lexical search (labeled honestly)

`lib.search("payment 8080")` / `GET /search` / "search payment 8080" in
the chat find facts and sources where **every query token appears
verbatim** (case-insensitive). No embeddings, no semantics: "payment"
will not match "refund". It is a discovery aid over what is stored.

### 11. Replay and proofs

Every mutation is an event in an append-only log. The whole database is a
fold over that log:

```python
clone = lib.replay()                # rebuilds current state, exactly
early = lib.replay(to_seq=41)       # state as of event 41
lib.conclusion_history(total["id"]) # every state a conclusion passed through
print(lib.render_proof(total["id"]))# answer -> facts -> sources -> events
```

```
= 4.6  (rule: sum_values)
  - payments-api . error-rate = 4.2  (valid from 2026-11-10)
      source: Incident note, 2026-11-10 14:00  "payments-api error-rate: 4.2"
  - auth-service . error-rate = 0.1  (valid from 2026-11-10)
      source: Incident note, 2026-11-10 14:00  "auth-service error-rate: 0.1"
```

## Layout

```
memorylib/
  clock.py     two-clock time handling (system + deterministic manual clock)
  errors.py    InsufficientEvidence / ConflictedValue / NotFound / ...
  db.py        sqlite schema (the event log is the source of truth)
  rules.py     ReadView (dependency-tracking) + built-in rules
  extract.py   document -> verified candidate facts (optional local LLM)
  importers.py real PDF/DOCX -> per-part sources + facts
  connectors/  bounded public-feed connectors (USGS, GitHub Status)
  library.py   MemoryLibrary: the whole public API
api/
  main.py      FastAPI demo server (REST + tiny pattern-matching chat)
  static/      chat UI with import review and source inspector
tests/         unit + API + UI + hypothesis property tests
demo.py        the full narrated walkthrough
demo_real.py   live/public-feed demo (USGS + GitHub Status)
```

## Design decisions and honest limits

- **Storage is stdlib sqlite3.** Zero setup on a small laptop; the engine
  logic (bitemporal versions, events, dependency tracking) is independent
  of the storage layer. A Postgres backend can replace `db.py` later.
- **Corrections with a new value do not inherit the old excerpt** - a
  changed claim needs its own evidence, otherwise proofs would quote text
  saying something else.
- **Supports are read-based**: whatever a rule reads counts as a support.
  Slightly conservative (a rule reading facts it ignores still depends on
  them), which errs toward recomputing too much, never too little.
- **New facts revive stalled conclusions** (invalid/conflicted ones are
  retried when facts arrive); valid conclusions are only recomputed when
  something they actually support on changes.
- **Merge matching is by (entity, predicate)** against ALL active facts,
  so re-merging an unresolved branch is idempotent (no duplicates).
  Conflicts are resolved by humans; there is no auto-merge strategy.
- **Disagreement requires overlapping valid windows.** Facts valid in
  disjoint periods ("maintenance Mar 10-12", "up Mar 12-20") are a
  timeline, not a conflict - the latest-starting window answers.
  Window queries (`window_from`/`window_to`) answer "what held any time
  during this period?". Resolving a conflict retracts only the kept
  fact's actual competitors (different value AND overlapping window) -
  a disjoint fact linked to the conflict is innocent and stays active.
- **Evidence is verified at the door**: a cited source must exist and be
  live; an excerpt must be a verbatim span of that source's content;
  an excerpt without a source is rejected as an unverifiable quote. Note
  the boundary: verbatim-checking proves the text EXISTS, not that it
  SUPPORTS the claim - entailment is the human's call (adversarial
  extraction cases in `tests/test_extract.py`).
- **Nested entity merges are split in reverse order.** Splitting an inner
  merge while the survivor is itself merged would misattribute facts, so
  it is rejected atomically with the outer merge named.
  A merged-away entity whose merge moved only purged facts is purged with
  its merge event; a fixpoint sweep frees a survivor whose only tie was
  the purged alias. Aliases backed by independently sourced facts (or
  moving no facts at all) survive - undoable, legitimate history.
- **`correct_fact(value=None)` sets an explicit JSON null**; omitting the
  argument leaves the value alone (an `_UNSET` sentinel separates them).
- **Every event carries an `actor`** (default `"system"`; pass `actor=`
  on mutators) so the audit log says who did what.
- **Writes are serialized** through one reentrant lock on the engine
  (`check_same_thread=False` connection + lock): safe for the FastAPI
  threadpool, still single-writer by design.
- **The chat UI is a demo shell**: it pattern-matches question shapes onto
  engine queries. Conflicts are resolved from the UI's conflict panel.
- **What "never guesses" covers**: the *engine* never picks between
  conflicting evidence, never fabricates a missing fact, and never answers
  from an unsupported conclusion. The *extractors* are different: rule-based
  or LLM proposals are best-effort and can misread a document - they only
  propose candidates, verbatim-checked and human-confirmed before anything
  becomes a fact.
- Single-process, single-writer. Realtime multi-user collaboration is
  future work; branches + merge are the collaboration model today.
- **Input boundaries are enforced**: inverted valid-time windows, malformed
  timestamps and non-JSON values are rejected before anything is written;
  hostile strings (SQL-injection-shaped, unicode, empty) are stored as
  inert data - all pinned by `tests/test_validation.py`.
- **Durability**: a file-backed database survives process restarts
  (API-level restart test included).
- **Performance** (measured in a Linux CI sandbox on modest x86 hardware,
  sandbox, NOT on an M1): 300 fact assertions ~0.4s,
  50 corrections with dependency recompute ~0.45s, full replay of 752
  events ~0.03s. The engine is idle-friendly: no background services.

## A 5-minute demo script (for presenting the project)

The demos tell a synthetic production-incident story (a fictional
deploy/rollback of a `payments-api` service - no real company or customer
data):

1. `python3 demo.py` - narrates the whole story in the terminal:
   deploy log + runbook in -> service brief derived -> incident starts ->
   recompute -> deploy feed vs status page disagree -> merge conflict ->
   on-call resolves -> proof -> entity merge/split -> retraction and
   privacy purge -> replay.
2. `uvicorn api.main:app --reload`, open http://127.0.0.1:8000/ :
   - ask "what is current_version of payments-api" while the deploy log
     and status page disagree - the chat lists both candidates with their
     sources instead of guessing;
   - resolve the conflict with a **keep this** button in the panel;
   - click the conclusion to expand its proof tree down to source quotes;
   - ask "history of status of payments-api" to show both clocks at work.
3. `python3 -m pytest tests/ -q` - the correctness claims, executed.
4. `python3 demo_extract.py` - document -> verified candidate facts ->
   human confirm, including a hallucinated quote getting rejected.

## Testing philosophy

The engine's value is its correctness claims, so they are tested directly:

- bitemporal: corrections preserve both clocks; time travel is exact
- dependencies: targeted recompute, invalidation, cascades, revival
- conflicts: never decided, tracked, resolvable, auto-resolving
- branches: copies are independent; merges never silently overwrite
- entities: merge/split restores exactly the moved facts
- deletion: retraction keeps belief history while scrubbing content;
  purge removes values/derived data from all tables AND the event log,
  verified with uniquely identifiable private values (`test_purge.py`)
- review regressions: nested-merge split ordering, duplicate-content
  sources, cross-source quotes, disjoint windows, merge idempotency,
  evidence verification, unknown-entity APIs (`test_review_fixes.py`)
- replay: full and partial replay reproduce state exactly
- properties (hypothesis): random operation sequences keep invariants -
  replay fidelity, one-open-conflict-per-disagreement, valid conclusions
  only rest on live supports
