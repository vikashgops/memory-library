# Capability matrix (tested vs not)

This file says exactly what the project does today, what is only
partially covered, and what is absent. Test counts refer to the full
pytest suite (`python3 -m pytest tests/ -q` - 243 tests in the
development sandbox, 217 plus the optional UI file skipped in a
minimal install), verified in a clean venv on Linux.

tests/test_scale.py is the volume suite: 10,000-fact ingest (50,000
with `ML_SCALE=big`), 500-deep correction chains, 25-branch merge
roundtrips, 60-source conflict clusters, entity merge/split over 400
facts, purge and full replay snapshot-equality over thousands of
events, and a seeded fuzz that pins the incremental conflict refresh
to the old full-scan semantics. Measured on this sandbox: 10k facts
ingest in ~0.4 s (the pre-optimization full-branch conflict rescan
made the same ingest quadratic, projected ~5 min).

## Engine (memorylib/ - pure Python + SQLite) - implemented and tested

| Capability | Status | Notes |
| --- | --- | --- |
| Bitemporal facts (valid time + recorded time) | Tested | corrections never overwrite; both clocks queryable |
| Corrections, retractions, fact history | Tested | old versions closed with `superseded_at` |
| Source registry + verbatim excerpt validation | Tested | excerpt must be a verbatim span of the cited source |
| Dependency engine (derived conclusions) | Tested | support tracking, cascade recompute, invalid/conflicted states, revival; re-deriving the same question reuses the conclusion (list params treated as unordered - set-like built-ins only; order-meaningful custom rule params unsupported, see README) |
| Built-in rules: sum/avg/min/max/count/latest_value | Tested | custom rules via `register_rule` |
| Conflict detection + records | Tested | disagreement requires overlapping half-open valid windows |
| Human conflict resolution | Tested | retracts only true competitors (different value AND overlapping window) |
| Branches + merge | Tested | idempotent merges, disagreements become conflicts, nested-merge/split ordering guards |
| Entity merge + split (undo) | Tested | facts written during a merge stay with the survivor |
| Retraction (`delete_source`) | Tested | belief history kept on purpose |
| Purge (`purge_source`) | Tested | irreversible, provenance-aware scrub across tables + event log; replay stays snapshot-equal |
| Event-sourced replay (full and `to_seq`) | Tested | rebuilt state snapshot-equal to live state |
| Proof rendering + conclusion history | Tested | answer -> facts -> source quotes -> events |
| Extraction pipeline (candidates -> verify -> human confirm) | Tested | RuleBasedExtractor path |
| Input validation, transactional atomicity | Tested | crashed operations roll back completely |
| Durability across process restarts | Tested | file-backed DB, API-level restart test |
| What-if dry run (`lib.what_if`) | Tested | replay-fork + real code path; diff of facts, conclusions, conflicts, entities; store provably unchanged; preview matches the real operation (checked inside the stateful random walk) |
| Integrity audit (`lib.check_integrity`) | Tested | sqlite check, event log, verbatim evidence, supports, conflicts, replay equality; tamper-detection tests |
| Crash safety (kill -9 mid-write) | Tested | subprocess killed at 3 different moments; reopened store passes the audit and keeps every acknowledged write |
| Thread safety (one library, many threads) | Tested | 12 writer threads; mixed readers/deleters (reads now take the engine lock) |
| Stateful random walk | Tested | Hypothesis drives every mutation; full audit after every step; ML_SCALE=big runs 600 sequences x 60 steps |
| Lexical search (`lib.search`) | Tested | verbatim all-token match over facts + sources; no semantics, labeled as such |
| PDF/DOCX import (`importers.py`) | Tested | one source per PDF page / DOCX heading section; raw verbatim excerpts (multi-paragraph sections and wrapped lines import); one entity per DOCUMENT - same-title/same-heading distinct documents never merge (deterministic disambiguation + visible identity_note); explicit `entity=` is the only cross-file continuation; whole store is one transaction (mid-store failure rolls back facts, sources, retractions and bookkeeping; a failed re-import leaves the previous version intact); identity lookups are branch-scoped (unconfirmed staging never claims a title); section lineage keys on heading slug (reorder-safe; rename = remove + add); unchanged re-import adds no facts and no sources |
| USGS connector | Tested (offline fixtures) + one-shot live check | stable event-ID identity, per-revision sources, zero-growth re-ingest, malformed features skipped explicitly |
| GitHub Status connector | Tested (offline fixtures) + one-shot live check | updates as disjoint-window timeline (mid-incident valid-time queries answerable); provider edits reconcile in place via stable update ids; whole-payload validation before any write |
| Bounded fetching (`connectors/_fetch.py`) | Tested | https-only, host allowlist re-checked after redirects, 10 MB cap, timeout |

## API (api/main.py, FastAPI) - implemented and tested (tests/test_api.py)

Sources (add/list/inspect/delete/purge), facts (assert/correct/retract/
query/history), value + knowledge-at queries, derive/conclusions/history,
proofs (JSON + text), branches (list/create/merge), conflicts
(list/resolve), entities (create/merge/split), replay, events, lexical
`/search`, document import (`POST /import` stages onto an `import-*`
branch; `GET /import/{branch}` lists exactly the candidates that import
staged - inherited fork copies of pre-existing main facts are never
listed; `POST /import/{branch}/confirm` asserts only explicitly accepted
staged ids onto main and refuses any other id, batch rejected before
any write), and a tolerant pattern-matching `/ask` chat endpoint.

Upload safety on `/import`: 25 MB cap (413), extension + magic-byte check
(400), filename sanitized to its basename (no path traversal), parser
failures write nothing (extract-then-store; validated before the
staging branch exists). The identity bookkeeping facts
(`document_path`, `document_parts_*`) are provenance metadata, not
review candidates.

## Demo UI (api/static/index.html) - covered by automated UI tests

- chat questions: natural-ish ("current version payment api"), "history of
  X of Y" with full UTC timestamps (true-from vs learned), "proof of <id>",
  "search <terms>"
- import review panel: staged page/section text candidates start
  UNCHECKED, confirm disabled until explicit selection, per-candidate
  source inspector link, changed values flagged with the current value
- open-conflict cards with a **keep this** resolution button
- conclusions list with status badges and expandable proof trees
- branch selector (selection preserved across reloads)

tests/test_ui.py drives the real rendered page with Playwright (skipped
when Playwright is not installed - an optional dev dependency).

**Library/API-only (no UI button):** adding sources/facts, corrections,
retraction, purge, derive, entity merge/split, replay, event log.

## Known limits (by design or not yet done)

- **OllamaExtractor is implemented but NOT validated against a live
  model** in the build environment. The tested extraction path is the
  deterministic RuleBasedExtractor. The Ollama path needs a local Ollama
  install and a pulled model on the user's machine; treat its output
  quality as unverified until tried.
- **Human confirm is a review gate, not a truth guarantee.** The verbatim
  check proves the quoted words exist in the source; it does not prove
  the extracted claim is what those words mean. A human reviewing each
  candidate is the boundary.
- **API has no authentication, users, or permissions.** It is a local
  demo server: run it on localhost only, do not expose it to a network.
  Single process, single writer (SQLite).
- **Purge is not a forensic erase.** It is a logical removal inside the
  database file plus a best-effort VACUUM with `PRAGMA secure_delete=ON`.
  Backups, exported copies, zips already shared, and OS/disk-level
  remnants are outside its reach.
- **Empty-alias limitation:** an entity alias whose merge moved NO facts
  is not tied to any source, so purge does not claim it.
- **Chat is tolerant pattern matching, not an LLM.** Entity/predicate
  names match with a confidence floor and ambiguity margin; ambiguous
  questions are asked back, never guessed, and mutations are never
  fuzzy-chosen. Arbitrary language returns a fallback message.
- **Connectors: live checks were one-shot manual runs.** Tests never
  touch the network; no repeated-fetch live correction capture, and only
  githubstatus.com was fetched among Statuspage hosts. Component statuses
  are the currently reported values - the feed carries no per-update
  component history and none is invented.
- **Import extraction is plain text only.** PDF layout/images/tables are
  not recovered; DOCX provenance unit is the heading section (DOCX has no
  stable pages).
- **Performance numbers were measured on a Linux x86 CI sandbox, not on
  an M1 Mac.** No M1 measurement exists. The scale suite sizes are in
  tests/test_scale.py (`ML_SCALE=standard|big`).

## Absent (not implemented)

- Image/scanned-document import (no OCR); PDF/DOCX import is text only
- Semantic/similarity search, embeddings, vector store (search is
  verbatim lexical token matching, labeled as such)
- Realtime multi-user collaboration (branches + merge is the
  collaboration model today)
- Cloud sync, encryption at rest, RBAC, audit UI

## Still NOT verified (read before you claim anything publicly)

- Never run on the owner's 8 GB M1 MacBook; timings are from a Linux sandbox.
- The Ollama extractor path was not validated against a live local model.
- Single-process, single-connection design: threads are safe, multiple
  processes writing one file are not a supported mode.
