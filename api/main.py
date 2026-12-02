"""FastAPI demo server for the memory library.

The chatbot here is deliberately a thin demo interface: it pattern-matches
questions onto structured engine queries. All truth comes from the engine's
facts, conflicts and proofs - never from a model's guess.

Run:  uvicorn api.main:app --reload
"""

from __future__ import annotations

import difflib
import json
import os
import re
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

from memorylib import MemoryLibrary, NotFound, MemoryLibError
from memorylib.importers import anchor_identity, extract_document, store_import

DB_PATH = os.environ.get(
    "MEMORY_DB",
    str(Path(__file__).resolve().parent.parent / "memory.db"))

lib = MemoryLibrary(DB_PATH)
app = FastAPI(title="Memory Library", version="0.1.0")

# Review-gate manifest: the fact ids each staged import proposed.
# A staging branch inherits a copy of every current main fact at fork
# time, so "facts on the branch" is NOT "facts this import staged" -
# only the manifest distinguishes the proposal from the inheritance.
# Stored in the database itself, so a server restart keeps the gate.
lib.conn.execute(
    "CREATE TABLE IF NOT EXISTS import_manifest"
    "(branch TEXT PRIMARY KEY, fact_ids TEXT NOT NULL)")
lib.conn.commit()


def _is_bookkeeping(predicate: str) -> bool:
    """Identity bookkeeping is anchored by anchor_identity, never
    reviewable content."""
    return predicate == "document_path" or \
        predicate.startswith("document_parts_")


def _manifest_fact_ids(branch: str) -> set[str] | None:
    row = lib._one_row(
        "SELECT fact_ids FROM import_manifest WHERE branch = ?", (branch,))
    if row is None:
        return None
    return set(json.loads(row["fact_ids"]))
STATIC = Path(__file__).resolve().parent / "static"
UPLOAD_DIR = Path(os.environ.get(
    "MEMORY_UPLOADS",
    str(Path(__file__).resolve().parent.parent / "uploads")))


def guard(fn):
    try:
        return fn()
    except NotFound as exc:
        raise HTTPException(404, str(exc))
    except MemoryLibError as exc:
        raise HTTPException(400, str(exc))


# -- request bodies --------------------------------------------------------


class SourceIn(BaseModel):
    title: str
    content: str
    actor: str = "system"


class FactIn(BaseModel):
    entity: str
    predicate: str
    value: object
    valid_from: str
    valid_to: str | None = None
    source_id: str | None = None
    excerpt: str | None = None
    branch: str = "main"
    actor: str = "system"


class CorrectionIn(BaseModel):
    # Every field optional; an explicitly-sent null value is honored (it is
    # NOT the same as the field being absent).
    value: object | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    source_id: str | None = None
    excerpt: str | None = None
    actor: str = "system"


class DeriveIn(BaseModel):
    rule: str
    params: dict
    branch: str = "main"


class BranchIn(BaseModel):
    name: str
    from_branch: str = "main"


class MergeIn(BaseModel):
    into: str = "main"


class ResolveIn(BaseModel):
    keep_fact_id: str


class EntityMergeIn(BaseModel):
    keep: str
    drop: str


class AskIn(BaseModel):
    question: str
    branch: str = "main"


# -- sources ----------------------------------------------------------------


@app.post("/sources")
def add_source(body: SourceIn):
    return {"id": lib.add_source(body.title, body.content)}


@app.get("/sources")
def list_sources():
    return lib.sources()


@app.get("/sources/{source_id}")
def get_source(source_id: str):
    """Source inspector: the raw captured content behind a fact."""
    return guard(lambda: _source_or_404(source_id))


def _source_or_404(source_id: str):
    source = lib.get_source(source_id)
    if source is None:
        raise NotFound(f"source {source_id}")
    return source


# -- imports (review-gated) ---------------------------------------------------


def _staging_branch_for(stem: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-") or "document"
    name = f"import-{base}"
    existing = set(lib.branches())
    n = 2
    candidate = name
    while candidate in existing:
        candidate = f"{name}-{n}"
        n += 1
    return candidate


MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
_MAGIC = {".pdf": b"%PDF", ".docx": b"PK\x03\x04"}


@app.post("/import")
async def import_upload(file: UploadFile, entity: str = Form(default=None)):
    """Upload a PDF/DOCX onto a fresh staging branch for review.

    Nothing touches main on upload: facts land on an isolated
    import-* branch, and only facts the reviewer explicitly accepts
    via /import/{branch}/confirm are asserted onto main. The file is
    fully parsed and validated BEFORE the staging branch is created,
    so a parser/validation failure writes nothing and leaves no
    branch. ``entity`` continues an existing document intentionally
    (an edit that arrived under a new filename)."""
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in _MAGIC:
        raise HTTPException(
            400, f"unsupported file type {suffix!r}; supported: .pdf, .docx")
    body = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(body) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"file larger than {MAX_UPLOAD_BYTES} bytes")
    if not body.startswith(_MAGIC[suffix]):
        raise HTTPException(
            400, f"file content does not look like a {suffix} file")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    # Path(...).name strips any directory components from the client
    # filename - no path traversal into or out of the upload dir.
    dest = UPLOAD_DIR / Path(file.filename).name
    dest.write_bytes(body)

    try:
        doc_title, parts = extract_document(dest)
    except Exception as exc:
        raise HTTPException(400, f"could not parse {dest.name}: {exc}")
    branch = _staging_branch_for(dest.stem)

    def run():
        lib.create_branch(branch)
        before = {f["id"] for f in lib.current_facts(branch)}
        report = store_import(lib, dest, doc_title, parts, branch=branch,
                              entity=entity)
        # the import's own proposal: facts it wrote, minus identity
        # bookkeeping (anchored at confirm, not reviewable content)
        own = [f["id"] for f in lib.current_facts(branch)
               if f["id"] not in before
               and not _is_bookkeeping(f["predicate"])]
        with lib._atomic():
            lib.conn.execute(
                "INSERT OR REPLACE INTO import_manifest(branch, fact_ids)"
                " VALUES (?,?)", (branch, json.dumps(own)))
        return {"branch": branch, "report": report,
                "facts": _staged_facts(branch)}
    return guard(run)


def _staged_facts(branch: str):
    """The facts this import proposed - never inherited branch copies.

    A branch fork copies every current main fact, so branch membership
    alone cannot define the proposal. Imports through POST /import are
    scoped by the durable manifest; any other branch (created directly
    and written by hand) falls back to facts written onto the branch
    itself (branched_from is NULL), which is the same boundary: content
    that branch proposed, not content it inherited.
    """
    own_ids = _manifest_fact_ids(branch)
    facts = lib.current_facts(branch)
    if own_ids is not None:
        # the manifest is the proposal: listed even when main already
        # holds the same value (a re-confirm then absorbs it cleanly)
        facts = [f for f in facts if f["id"] in own_ids]
    else:
        facts = [f for f in facts if f["branched_from"] is None]
    main_values = {(f["entity_id"], f["predicate"]): f["value"]
                   for f in lib.current_facts("main")}
    entity_names = {e["id"]: e["name"] for e in lib.entities()}
    staged = []
    for f in facts:
        if _is_bookkeeping(f["predicate"]):
            continue  # identity bookkeeping, not reviewable content
        key = (f["entity_id"], f["predicate"])
        main_value = main_values.get(key)
        if own_ids is None and main_value is not None \
                and main_value == f["value"]:
            continue  # inherited unchanged from main - nothing to review
        value = json.loads(f["value"])
        text = value if isinstance(value, str) else json.dumps(value)
        item = {
            "fact_id": f["id"],
            "entity": entity_names.get(f["entity_id"], f["entity_id"]),
            "predicate": f["predicate"],
            "value_preview": text[:200] + ("..." if len(text) > 200 else ""),
            "value_chars": len(text),
            "source_id": f["source_id"], "excerpt": f["excerpt"],
        }
        if main_value is not None:
            # a changed value is exactly what review must see: flag what
            # main currently believes
            old = json.loads(main_value)
            old_text = old if isinstance(old, str) else json.dumps(old)
            item["replaces_preview"] = old_text[:200]
        staged.append(item)
    return staged


@app.get("/import/{branch}")
def import_review(branch: str):
    """The proposed facts of a staged import, for the review UI."""
    if branch not in lib.branches():
        raise HTTPException(404, f"branch {branch}")
    return {"branch": branch, "facts": _staged_facts(branch)}


class ConfirmIn(BaseModel):
    accepted_fact_ids: list[str]


@app.post("/import/{branch}/confirm")
def import_confirm(branch: str, body: ConfirmIn):
    """Human confirm: assert the EXPLICITLY ACCEPTED staged facts onto main.

    Acceptance is per-fact and explicit - the branch merge machinery is
    not used here, because merging a branch is not the same as a human
    validating each candidate. Only facts THIS import staged (the
    review manifest) are confirmable: any other id - an inherited
    branch copy, a fact from main, anything else - is refused outright
    and the whole batch is refused with it, before any write. Facts
    identical to what main already believes are absorbed, not errors.
    The whole batch - content facts and the identity bookkeeping that
    anchors them - is ONE transaction: a failure partway through
    leaves main untouched and a retry confirms cleanly.

    Identity is revalidated at confirm time: two staged imports can
    hold same-title documents on different branches, and if main has
    anchored a different document under the staged name in the
    meantime, the confirmed document is disambiguated (reported under
    ``identity_notes``) rather than conflated into that entity. The
    staging branch is kept as the review record."""
    if branch not in lib.branches():
        raise HTTPException(404, f"branch {branch}")

    def run():
        with lib._atomic():
            staged = {f["fact_id"]: f for f in _staged_facts(branch)}
            rows = {f["id"]: f for f in lib.current_facts(branch)}
            report = {"asserted": [], "absorbed": [], "conflicts": [],
                      "identity_notes": []}
            # every accepted id must be one of this import's own staged
            # facts - validated BEFORE the first write, so a foreign id
            # refuses the whole batch and main stays untouched
            unknown = [fid for fid in body.accepted_fact_ids
                       if fid not in staged]
            if unknown:
                raise MemoryLibError(
                    f"facts not staged by this import on {branch}: "
                    f"{', '.join(unknown)}")
            # revalidate each accepted document's identity against main
            # and anchor its bookkeeping there (see anchor_identity)
            entity_names: dict[str, str] = {}
            for eid in {rows[fid]["entity_id"]
                        for fid in body.accepted_fact_ids if fid in rows}:
                staged_name = lib.get_entity(eid)["name"]
                main_name, note = anchor_identity(lib, staged_name, branch)
                entity_names[eid] = main_name
                if note:
                    report["identity_notes"].append(note)
            for fid in body.accepted_fact_ids:
                if fid in report["absorbed"]:
                    continue
                row = rows[fid]
                entity = entity_names[row["entity_id"]]
                existing = lib.value_of(entity, row["predicate"])
                if existing["status"] == "value" and \
                        existing["value"] == json.loads(row["value"]):
                    report["absorbed"].append(fid)
                    continue
                new_id = lib.assert_fact(
                    entity, row["predicate"], json.loads(row["value"]),
                    row["valid_from"], valid_to=row["valid_to"],
                    source_id=row["source_id"], excerpt=row["excerpt"],
                    actor="import-review")
                report["asserted"].append(new_id)
            open_conflicts = lib.conflicts("main", open_only=True)
            report["conflicts"] = [c["id"] for c in open_conflicts]
            return report
    return guard(run)


@app.delete("/sources/{source_id}")
def delete_source(source_id: str):
    """Retraction: content scrubbed, facts retracted, belief history kept."""
    return guard(lambda: {"deleted": lib.delete_source(source_id) or source_id})


@app.post("/sources/{source_id}/purge")
def purge_source(source_id: str):
    """Irreversible purge: source-derived facts, dependent conclusions,
    orphaned entities and their events are removed everywhere, so neither
    time travel nor replay can recover them."""
    return guard(lambda: lib.purge_source(source_id))


# -- facts ------------------------------------------------------------------


@app.post("/facts")
def assert_fact(body: FactIn):
    return guard(lambda: {"id": lib.assert_fact(**body.model_dump())})


@app.post("/facts/{fact_id}/correct")
def correct_fact(fact_id: str, body: CorrectionIn):
    # exclude_unset: only fields the caller actually sent - an explicit null
    # value must survive as a real "set to null" correction.
    return guard(lambda: {"id": lib.correct_fact(
        fact_id, **body.model_dump(exclude_unset=True))})


@app.post("/facts/{fact_id}/retract")
def retract_fact(fact_id: str, reason: str = "retracted"):
    return guard(lambda: {"retracted": lib.retract_fact(fact_id, reason) or fact_id})


@app.get("/facts")
def list_facts(branch: str = "main", entity: str | None = None,
               predicate: str | None = None, window_from: str | None = None,
               window_to: str | None = None):
    entity_id = None
    if entity:
        entity_id = lib.resolve_entity(entity)
        if entity_id is None:
            return []  # unknown entity means no facts, never an unfiltered list
    facts = lib.current_facts(branch, entity_id=entity_id,
                              predicate=predicate,
                              window_from=window_from, window_to=window_to)
    # import identity bookkeeping is provenance metadata, not knowledge
    return [f for f in facts
            if f["predicate"] != "document_path"
            and not f["predicate"].startswith("document_parts_")]


@app.get("/facts/history")
def fact_history(entity: str, predicate: str, branch: str = "main"):
    return lib.fact_history(entity, predicate, branch)


@app.get("/facts/{fact_id}")
def fact_detail(fact_id: str):
    """One fact with its source and event trail (drives the UI panels)."""
    return guard(lambda: lib.proof_fact(fact_id))


@app.get("/value")
def value_of(entity: str, predicate: str, branch: str = "main",
             valid_at: str | None = None, window_from: str | None = None,
             window_to: str | None = None):
    return lib.value_of(entity, predicate, branch, valid_at,
                        window_from, window_to)


@app.get("/search")
def search(q: str, branch: str = "main", limit: int = 20):
    """Lexical (verbatim token) search over current facts and sources.
    Labeled honestly: no embeddings, no semantics."""
    return lib.search(q, branch=branch, limit=limit)


@app.get("/knowledge-at")
def knowledge_at(recorded: str, valid_at: str | None = None,
                 entity: str | None = None, predicate: str | None = None,
                 branch: str = "main"):
    return lib.knowledge_at(recorded, valid_at, entity, predicate, branch)


# -- conclusions and proofs ---------------------------------------------------


@app.post("/derive")
def derive(body: DeriveIn):
    return guard(lambda: lib.derive(body.rule, body.params, body.branch))


@app.get("/conclusions")
def list_conclusions(branch: str = "main", include_closed: bool = False):
    return lib.conclusions(branch, include_closed)


@app.get("/conclusions/{conclusion_id}/history")
def conclusion_history(conclusion_id: str):
    return guard(lambda: lib.conclusion_history(conclusion_id))


@app.get("/proof/{conclusion_id}")
def proof(conclusion_id: str):
    return guard(lambda: lib.proof(conclusion_id))


@app.get("/proof/{conclusion_id}/text", response_class=PlainTextResponse)
def proof_text(conclusion_id: str):
    return guard(lambda: lib.render_proof(conclusion_id))


# -- branches and conflicts ---------------------------------------------------


@app.get("/branches")
def list_branches():
    # main always exists as the default branch, even before anything
    # is written to it
    return ["main"] + [b for b in lib.branches() if b != "main"]


@app.post("/branches")
def create_branch(body: BranchIn):
    return guard(lambda: {"created": lib.create_branch(body.name, body.from_branch)
                          or body.name})


@app.post("/branches/{name}/merge")
def merge_branch(name: str, body: MergeIn):
    return guard(lambda: lib.merge_branch(name, body.into))


@app.get("/conflicts")
def list_conflicts(branch: str = "main", open_only: bool = False):
    return lib.conflicts(branch, open_only)


@app.post("/conflicts/{conflict_id}/resolve")
def resolve_conflict(conflict_id: str, body: ResolveIn):
    return guard(lambda: {"resolved": lib.resolve_conflict(conflict_id, body.keep_fact_id)
                          or conflict_id})


# -- entities -----------------------------------------------------------------


@app.post("/entities/{name}")
def add_entity(name: str):
    return {"id": lib.add_entity(name)}


@app.post("/entities/merge")
def merge_entities(body: EntityMergeIn):
    return guard(lambda: lib.merge_entities(body.keep, body.drop))


@app.post("/entities/split")
def split_entity(body: EntityMergeIn):
    return guard(lambda: lib.split_entity(body.keep, body.drop))


# -- replay and audit -----------------------------------------------------------


@app.get("/replay")
def replay(to_seq: int | None = None):
    return lib.replay(to_seq).snapshot()


@app.get("/events")
def events(type: str | None = None):
    return lib.events(type)


@app.get("/stats")
def stats(branch: str = "main"):
    """Live counters for the UI stats strip: what the store holds right now.
    Import identity bookkeeping is provenance metadata, not knowledge, so it
    is excluded from the fact count exactly as in /facts."""
    facts = [f for f in lib.current_facts(branch)
             if f["predicate"] != "document_path"
             and not f["predicate"].startswith("document_parts_")]
    return {
        "facts": len(facts),
        "sources": len([s for s in lib.sources() if not s["deleted"]]),
        "conclusions": len(lib.conclusions(branch, True)),
        "open_conflicts": len(lib.conflicts(branch, open_only=True)),
    }


@app.get("/what-if")
def what_if(operation: str, target: str):
    """Dry run: what would break if this source were deleted or purged, or
    this fact retracted. Nothing in the store changes."""
    return guard(lambda: lib.what_if(operation, target))


@app.get("/integrity")
def integrity(replay: bool = False):
    """Self-audit. replay=true also rebuilds the store from the event log
    and compares it with the live tables (cost grows with history)."""
    problems = lib.check_integrity(replay=replay)
    return {"ok": not problems, "problems": problems, "replay_checked": replay}


# -- demo chatbot ---------------------------------------------------------------


# -- tolerant name matching -----------------------------------------------
# The chat is NOT a natural-language model. It recognizes a few question
# shapes and then matches entity and predicate names tolerantly: spaces,
# hyphens, underscores and small typos are forgiven ("payment api" finds
# "payments-api"). Anything it cannot match gets the fallback text.

_FILLER = {"what", "is", "was", "whats", "what's", "the", "a", "an",
           "of", "for", "tell", "me", "show", "give", "please", "about"}
_MATCH_CUTOFF = 0.72
# If the runner-up is this close to the best score, the match is ambiguous:
# the chat names the candidates instead of silently picking one. Fuzzy
# matching is only ever used to READ; mutations always take exact ids.
_AMBIGUITY_MARGIN = 0.15


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _entity_names(branch: str) -> list[str]:
    live_ids = {f["entity_id"] for f in lib.current_facts(branch)}
    return [e["name"] for e in lib.entities()
            if e["id"] in live_ids and not e["merged_into"]]


def _best_scored(target: str, choices: list[str]):
    """-> (choice, score, ambiguous_with).

    choice is None below the confidence floor; ambiguous_with is set when
    a near-identical alternative scores almost as well, so the caller can
    ask instead of guessing. A raw exact match on the stored name is the
    only decisive one.
    """
    norm_target = _norm(target)
    raw = target.strip().lower()
    for choice in choices:
        if choice.lower() == raw:
            return choice, 1.0, None     # exact name as stored: decisive

    def score(choice: str) -> float:
        norm_choice = _norm(choice)
        if norm_choice == norm_target:
            return 0.95      # "payment api" == "payment-api", not decisive
        ratio = difflib.SequenceMatcher(
            None, norm_target, norm_choice).ratio()
        # containment: "redwood valley" inside "7 km SE of Redwood
        # Valley, CA (nc75465447)" is a strong but not decisive signal
        if len(norm_target) >= 4 and norm_target in norm_choice:
            return max(ratio, 0.85)
        return ratio

    scored = sorted(((score(c), c) for c in choices), reverse=True)
    if not scored or scored[0][0] < _MATCH_CUTOFF:
        return None, 0.0, None
    ambiguous = [c for s, c in scored[1:]
                 if scored[0][0] - s < _AMBIGUITY_MARGIN
                 and s >= _MATCH_CUTOFF]
    return scored[0][1], scored[0][0], ambiguous or None


def _best_match(target: str, choices: list[str]):
    choice, _, ambiguous = _best_scored(target, choices)
    return choice, ambiguous


def _match_entity(text: str, branch: str):
    return _best_match(text, _entity_names(branch))


def _match_predicate(text: str, branch: str):
    preds = {f["predicate"] for f in lib.current_facts(branch)}
    return _best_match(text, sorted(preds))


def _ambiguous_message(kind: str, best: str, others: list[str]) -> str:
    names = " or ".join([best, *others])
    return (f"That {kind} is ambiguous - did you mean {names}? "
            "Ask again with the exact name; I won't pick for you.")


def _answer_value(entity: str, predicate: str, branch: str) -> str:
    result = lib.value_of(entity, predicate, branch)
    if result["status"] == "value":
        return (f"{entity} / {predicate} = {result['value']}"
                f"  (proof: ask \"proof of\" with a conclusion id, or see fact "
                f"{result['fact_id']})")
    if result["status"] == "conflict":
        lines = ["I have conflicting facts and I won't guess:"]
        for c in result["candidates"]:
            src = c["source"] or "no source"
            lines.append(f"- {c['value']}  (from {src}, fact {c['fact_id']})")
        lines.append("Resolve the open conflict to settle it.")
        return "\n".join(lines)
    return f"I don't know: {result['reason']}."


def _utc(timestamp: str) -> str:
    """'2026-11-10T14:02:00+00:00' -> '2026-11-10 14:02:00 UTC' (the engine
    normalizes all timestamps to UTC)."""
    return timestamp[:19].replace("T", " ") + " UTC"


def _answer_history(entity: str, predicate: str, branch: str) -> str:
    rows = lib.fact_history(entity, predicate, branch)
    if not rows:
        return "No recorded history for that."
    contested = {fid for c in lib.conflicts(branch, open_only=True)
                 for fid in c["fact_ids"]}
    lines = []
    for row in rows:
        if not row["current"]:
            mark = f"superseded {_utc(row['superseded_at'])}"
        elif row["id"] in contested:
            mark = "active, part of an open conflict"
        elif row["valid_to"]:
            mark = f"held until {_utc(row['valid_to'])}"
        else:
            mark = "current"
        lines.append(
            f"- {row['value']}  (true from {_utc(row['valid_from'])}; "
            f"learned {_utc(row['recorded_at'])}; {mark})")
    return "Version history:\n" + "\n".join(lines)


def _resolve(kind: str, text: str, branch: str, matcher):
    """-> (choice, warning). warning is set when the match is ambiguous."""
    choice, ambiguous = matcher(text, branch)
    if ambiguous:
        return None, _ambiguous_message(kind, choice, ambiguous)
    return choice, None


def _entities_with_predicate(predicate: str, branch: str) -> set[str]:
    ids = {f["entity_id"] for f in lib.current_facts(branch)
           if f["predicate"] == predicate}
    return {e["name"] for e in lib.entities()
            if e["id"] in ids and not e["merged_into"]}


def _resolve_entity_for(text: str, predicate: str, branch: str):
    """Entity match with predicate-aware disambiguation: when names
    collide, only candidates that actually HAVE the asked predicate are
    considered; the chat asks only if that still leaves more than one."""
    names = _entity_names(branch)
    choice, score, ambiguous = _best_scored(text, names)
    if not choice:
        return None, None
    have_pred = _entities_with_predicate(predicate, branch)
    if ambiguous:
        have = [c for c in [choice, *ambiguous] if c in have_pred]
        if len(have) == 1:
            return have[0], None
        return None, _ambiguous_message("entity", choice, ambiguous)
    if choice in have_pred or not have_pred:
        return choice, None
    # decisive-looking match that LACKS the asked predicate: check for a
    # near-identical rival that has it before answering "I don't know"
    rivals = [c for c in names
              if c != choice and c in have_pred
              and _best_scored(text, [c])[1] >= score - _AMBIGUITY_MARGIN]
    if len(rivals) == 1:
        return rivals[0], None
    if rivals:
        return None, _ambiguous_message("entity", choice, rivals)
    return choice, None


def _free_form(tokens: list[str], branch: str):
    """Split '<predicate words> <entity words>' without 'of'.

    Predicates are a small closed vocabulary, so the leading tokens are
    matched against them first; the remaining text is matched against
    known entity names. Returns ((entity, predicate), None),
    (None, warning) or (None, None).
    """
    preds = sorted({f["predicate"] for f in lib.current_facts(branch)})
    best = None
    for size in range(1, min(4, len(tokens))):
        cand, score, _ = _best_scored(" ".join(tokens[:size]), preds)
        if cand and (best is None or score > best[0]):
            best = (score, cand, size)
    if not best:
        return None, None
    _, pred, size = best
    ent, warn = _resolve_entity_for(" ".join(tokens[size:]), pred, branch)
    if warn:
        return None, warn
    if ent:
        return (ent, pred), None
    return None, None


def _answer_search(terms: str, branch: str) -> str:
    result = lib.search(terms, branch=branch)
    lines = [f"Lexical search for {terms!r} (verbatim token match, "
             f"no semantics):"]
    if not result["facts"] and not result["sources"]:
        return lines[0] + "\nno matches."
    for f in result["facts"][:5]:
        preview = f["value_preview"]
        if len(preview) > 80:
            preview = preview[:80] + "..."
        lines.append(f"- fact: {f['entity']} / {f['predicate']} = {preview}")
    for s in result["sources"][:5]:
        lines.append(f"- source: {s['title']}")
    return "\n".join(lines)


def answer_question(question: str, branch: str) -> str:
    q = question.strip().rstrip("?")

    m = re.match(r"(?:search|find)\s+(?:for\s+)?(?P<terms>.+)$", q, re.I)
    if m:
        return _answer_search(m["terms"].strip(), branch)

    m = re.search(r"history of (?P<pred>.+?) (?:of|for) (?P<ent>.+)$", q, re.I)
    if m:
        pred, warn = _resolve("predicate", m["pred"].strip(), branch,
                              _match_predicate)
        if warn:
            return warn
        pred = pred or m["pred"].strip()
        ent, warn = _resolve_entity_for(m["ent"].strip(), pred, branch)
        if warn:
            return warn
        return _answer_history(ent or m["ent"].strip(), pred, branch)

    m = re.search(r"proof of (?P<cid>c-[0-9a-f]+)$", q, re.I)
    if m:
        try:
            return lib.render_proof(m["cid"])
        except NotFound:
            return "No conclusion with that id."

    m = re.search(r"(?:what is|what's|what was|tell me)\s+(?:the\s+)?"
                  r"(?P<pred>.+?) (?:of|for) (?P<ent>.+)$", q, re.I)
    if m:
        pred, warn = _resolve("predicate", m["pred"].strip(), branch,
                              _match_predicate)
        if warn:
            return warn
        pred = pred or m["pred"].strip()
        ent, warn = _resolve_entity_for(m["ent"].strip(), pred, branch)
        if warn:
            return warn
        return _answer_value(ent or m["ent"].strip(), pred, branch)

    tokens = [t for t in re.split(r"\s+", q.lower()) if t and t not in _FILLER]
    history = tokens[:1] == ["history"]
    if history:
        tokens = tokens[1:]
    if len(tokens) >= 2:
        found, warn = _free_form(tokens, branch)
        if warn:
            return warn
        if found:
            ent, pred = found
            if history:
                return _answer_history(ent, pred, branch)
            return _answer_value(ent, pred, branch)

    return ("I can answer questions like \"what is current_version of "
            "payments-api\" or just \"current version payment api\", "
            "\"history of status of payments-api\", and \"proof of "
            "<conclusion-id>\". I match entity and predicate names "
            "tolerantly (spaces, hyphens, small typos) - I do not "
            "understand arbitrary language.")


@app.post("/ask")
def ask(body: AskIn):
    return {"answer": answer_question(body.question, body.branch)}


@app.get("/", response_class=FileResponse)
def index():
    return FileResponse(STATIC / "index.html")
