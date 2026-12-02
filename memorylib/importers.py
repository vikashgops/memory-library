"""Document importers - real PDF and DOCX files with per-part provenance.

Every imported document becomes:

- one SOURCE per part (a PDF page, a DOCX section), holding the raw
  extracted text verbatim, titled with the file name and part locator;
- one FACT per part on the document's entity, with the predicate naming
  the part (``page_3``, ``section_2_introduction``) and an excerpt that
  is a RAW, untransformed span of that part's source text - the engine
  requires verbatim evidence, so nothing is normalized or rewrapped.

Importing is extract-then-store: the file is fully parsed and every
part's excerpt is validated BEFORE anything is written, so a parse or
validation failure leaves no partial import behind.

Re-importing a changed file corrects only the parts whose text changed,
so an edited document shows up as versioned history, not a duplicate;
parts that disappeared are retracted with the reason recorded.
Unchanged parts add no facts AND no sources.

Document identity: a document is its embedded title (or filename stem)
PLUS the path it was imported from, recorded as a ``document_path``
fact. Importing a different path under a title that is already taken
does NOT merge the two documents - the new import gets a deterministic,
disambiguated entity name (``Title (filename)``, reported under
``identity_note``) so two same-title documents can never overwrite or
retract each other's sections, even when their headings match. Each
import path keeps its own part registry (a ``document_parts_*`` fact),
which scopes retraction: re-importing a path retracts only that path's
removed parts. An intentional edit that arrives under a new filename
can continue the original document by passing ``entity=`` explicitly -
then the retraction scope is the whole document (every path it was
ever imported from).

Extraction is plain text only: layout, images and tables are not
recovered. That boundary is stated wherever imports are presented.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

MAX_EXCERPT = 160


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _excerpt(text: str) -> str | None:
    """A verbatim leading span of the RAW part text (from its first
    non-whitespace character). Never normalized: the engine checks
    evidence by verbatim inclusion, so the span must exist in the
    source exactly as stored."""
    start = len(text) - len(text.lstrip())
    span = text[start:start + MAX_EXCERPT]
    return span or None


def _slug(text: str, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return slug[:40] or fallback


# -- extraction (pure: no writes) --------------------------------------------


def extract_pdf(path: str | Path) -> tuple[str | None, list]:
    """Parse a PDF into (document title, parts); raises on bad input.

    ``parts`` is a list of (predicate, source_title, raw_page_text).
    """
    from pypdf import PdfReader

    path = Path(path)
    reader = PdfReader(str(path))
    try:
        doc_title = (reader.metadata or {}).get("/Title")
    except Exception:
        doc_title = None
    imported_at = _utcnow()
    parts = []
    for i, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        parts.append((f"page_{i}",
                      f"{path.name} page {i} (imported {imported_at})",
                      text))
    return doc_title, parts


def extract_docx(path: str | Path) -> tuple[str | None, list]:
    """Parse a DOCX into (document title, parts); raises on bad input.

    Paragraphs are grouped under the nearest preceding Heading 1/2/3;
    leading paragraphs before the first heading form a "preamble"
    section. DOCX has no stable page layout, so sections - not pages -
    are the provenance unit.
    """
    import docx

    path = Path(path)
    document = docx.Document(str(path))
    core = document.core_properties
    doc_title = core.title if core else None
    imported_at = _utcnow()

    sections: list[tuple[str, list[str]]] = []
    heading, buf = "preamble", []
    for para in document.paragraphs:
        style = (para.style.name or "") if para.style else ""
        if style.startswith("Heading") and para.text.strip():
            if buf:
                sections.append((heading, buf))
            heading, buf = para.text.strip(), []
        elif para.text.strip():
            buf.append(para.text.strip())
    if buf:
        sections.append((heading, buf))

    parts = []
    for i, (head, paragraphs) in enumerate(sections, start=1):
        text = "\n\n".join(paragraphs)
        predicate = f"section_{i}_{_slug(head, 'part')}"
        parts.append((predicate,
                      f"{path.name} section '{head}' (imported {imported_at})",
                      text))
    return doc_title, parts


EXTRACTORS = {".pdf": extract_pdf, ".docx": extract_docx}


def extract_document(path: str | Path) -> tuple[str | None, list]:
    """Dispatch on file extension; a clear error for anything else."""
    path = Path(path)
    extractor = EXTRACTORS.get(path.suffix.lower())
    if extractor is None:
        raise ValueError(
            f"unsupported file type {path.suffix!r}; "
            f"supported: {', '.join(sorted(EXTRACTORS))}")
    return extractor(path)


# -- storing (prevalidated, then written) --------------------------------------


def _registry_predicate(path_str: str) -> str:
    digest = hashlib.sha1(path_str.encode()).hexdigest()[:8]
    return f"document_parts_{digest}"


def _registry_facts(lib, entity_id: str, visible) -> dict[str, list]:
    """path-registry predicate -> list of part predicates, for one
    document entity, restricted to the visible branches (main plus the
    branch being imported to). An unconfirmed staging branch must never
    leak identity into another branch's import."""
    marks = ",".join("?" for _ in visible)
    rows = lib._rows(
        f"SELECT predicate, value FROM facts WHERE entity_id = ?"
        f" AND branch IN ({marks})"
        f" AND status = 'active' AND superseded_at IS NULL",
        (entity_id, *visible))
    return {r["predicate"]: json.loads(r["value"]) for r in rows
            if r["predicate"].startswith("document_parts_")}


def _known_paths(lib, entity_id: str | None, visible=("main",)) -> list[str]:
    """Recorded import paths of a document entity, newest record first,
    restricted to the visible branches (see _registry_facts)."""
    if entity_id is None:
        return []
    marks = ",".join("?" for _ in visible)
    rows = lib._rows(
        f"SELECT value FROM facts WHERE entity_id = ?"
        f" AND predicate = 'document_path' AND branch IN ({marks})"
        f" AND status = 'active' AND superseded_at IS NULL"
        f" ORDER BY recorded_at DESC",
        (entity_id, *visible))
    if not rows:
        return []
    return list(json.loads(rows[0]["value"]))


def _set_fact_value(lib, name, predicate, value, branch, actor):
    """Assert a bookkeeping fact, or correct it when the value changed;
    a no-op when the current value already matches."""
    current = lib.value_of(name, predicate, branch=branch)
    if current["status"] == "value" and current["value"] == value:
        return
    if current["status"] == "value":
        lib.correct_fact(current["fact_id"], value, valid_from=_utcnow(),
                         actor=actor)
    else:
        lib.assert_fact(name, predicate, value, _utcnow(),
                        branch=branch, actor=actor)


def _store_parts(lib, name: str, parts: list, branch: str,
                 actor: str) -> dict:
    """Store pre-extracted ``(predicate, source_title, raw_text)`` parts
    under an already-resolved entity name. No identity work, no
    retraction - the caller owns both. Every excerpt is validated
    BEFORE the first write, so a failure leaves nothing behind."""
    prepared = []
    for predicate, title, text in parts:
        excerpt = _excerpt(text) if text.strip() else None
        if text.strip() and (excerpt is None or excerpt not in text):
            raise ValueError(
                f"prepared excerpt for {predicate} is not a verbatim span "
                f"of its text - refusing to write a partial import")
        prepared.append((predicate, title, text, excerpt))

    report = {"entity": name, "parts": 0, "new": [], "unchanged": 0,
              "corrected": [], "empty": [], "retracted": []}
    for predicate, title, text, excerpt in prepared:
        report["parts"] += 1
        if not text.strip():
            report["empty"].append(predicate)
            continue
        current = lib.value_of(name, predicate, branch=branch)
        if current["status"] != "value" and branch != "main":
            # a staged re-upload of content main already has is
            # unchanged too - no duplicate fact, no duplicate source
            baseline = lib.value_of(name, predicate, branch="main")
            if baseline["status"] == "value" and baseline["value"] == text:
                report["unchanged"] += 1
                continue
        if current["status"] == "value" and current["value"] == text:
            report["unchanged"] += 1
            continue  # no new fact AND no new source
        # only a new or changed part earns a source (the new evidence)
        source_id = lib.add_source(title, text, actor=actor)
        if current["status"] == "value":
            lib.correct_fact(current["fact_id"], text,
                             valid_from=_utcnow(),
                             source_id=source_id,
                             excerpt=excerpt, actor=actor)
            report["corrected"].append(predicate)
        else:
            lib.assert_fact(name, predicate, text, _utcnow(),
                            source_id=source_id, excerpt=excerpt,
                            branch=branch, actor=actor)
            report["new"].append(predicate)
    return report


def _resolve_document_entity(lib, path: Path, path_str: str,
                             doc_title: str | None,
                             explicit_entity: str | None,
                             report: dict,
                             visible=("main",)) -> tuple[str, str | None]:
    """Which entity this document IS, as (entity_name, entity_id|None).

    An explicit ``entity=`` always means "this file is that document"
    and continues it, whatever its recorded paths. Otherwise the
    title/stem is used when it is free or already records THIS path; a
    title taken by a different path belongs to a different document, so
    the import gets a deterministic disambiguated name - never a silent
    merge.
    """
    base = (explicit_entity or "").strip() or \
        (doc_title or "").strip() or path.stem
    if explicit_entity:
        entity_id = lib.resolve_entity(base)
        known = _known_paths(lib, entity_id, visible)
        if entity_id is not None and path_str not in known:
            report["identity_note"] = (
                f"continuing {base!r} explicitly under a new path "
                f"{path_str!r} (already known from {known}); parts absent "
                f"from this file are retracted.")
        return base, entity_id

    digest = hashlib.sha1(path_str.encode()).hexdigest()[:6]
    candidates = [base, f"{base} ({path.name})",
                  f"{base} ({path.name} #{digest})"]
    for i, name in enumerate(candidates):
        entity_id = lib.resolve_entity(name)
        known = _known_paths(lib, entity_id, visible)
        if entity_id is None or not known:
            if i > 0:
                report["identity_note"] = (
                    f"{candidates[0]!r} is already a different document "
                    f"(imported from "
                    f"{_known_paths(lib, lib.resolve_entity(candidates[0]), visible)}); "
                    f"this import uses {name!r}. Pass entity= to continue "
                    f"an existing document intentionally.")
            return name, entity_id if (entity_id and not known) else None
        if path_str in known:
            return name, entity_id
    # all three candidates taken by other paths: the hashed name is
    # effectively unique, so this is unreachable in practice
    return candidates[-1], None


def _section_slug(predicate: str) -> str | None:
    """The heading slug of a DOCX section predicate, or None for
    positional parts (PDF pages stay positional: page 3 is page 3)."""
    m = re.match(r"section_\d+_(.+)", predicate)
    return m.group(1) if m else None


def store_import(lib, path: str | Path, doc_title: str | None,
                 parts: list, branch: str = "main",
                 actor: str = "doc-importer",
                 entity: str | None = None) -> dict:
    """Store extracted parts as one document.

    Two guarantees:
    - everything is validated BEFORE the first write, and the whole
      store runs in one library transaction: a failure at any point -
      including mid-way through the writes - rolls back facts, sources,
      retractions and bookkeeping together, so a previous version is
      never retracted without its replacement;
    - identity follows _resolve_document_entity: one entity per
      document, explicit ``entity=`` for intentional continuation.

    Section lineage across re-imports is keyed on the heading slug, not
    the section number, so reordering sections keeps each section's
    version history; renaming a heading reads as remove + add (stated
    in the README). PDF pages are positional by nature.
    """
    with lib._atomic():
        return _store_import_inner(lib, path, doc_title, parts,
                                   branch, actor, entity)


def _store_import_inner(lib, path, doc_title, parts, branch, actor,
                        entity) -> dict:
    path = Path(path)
    path_str = str(path.resolve())
    # prevalidate every part's evidence before any write
    prepared = []
    for predicate, title, text in parts:
        excerpt = _excerpt(text) if text.strip() else None
        if text.strip() and (excerpt is None or excerpt not in text):
            raise ValueError(
                f"prepared excerpt for {predicate} is not a verbatim span "
                f"of its text - refusing to write a partial import")
        prepared.append([predicate, title, text, excerpt])

    # Identity scope: an import to main answers to main alone (a staged,
    # unconfirmed import never claims a title there). An import to a
    # STAGING branch must also disambiguate against every other staging
    # branch's identity claims, so two staged same-title documents can
    # never collide when both are later confirmed. Content stays
    # branch-local either way; only identity records are consulted.
    visible = ("main",) if branch == "main" \
        else tuple(["main", *lib.branches()])
    report = {"parts": 0, "new": [], "unchanged": 0,
              "corrected": [], "empty": [], "retracted": []}
    name, entity_id = _resolve_document_entity(
        lib, path, path_str, doc_title, entity, report, visible)
    report["entity"] = name
    known_paths = _known_paths(lib, entity_id, visible)

    # which old parts this import replaces: this path's registry, or the
    # whole document for an explicit entity= continuation
    old_parts: set[str] = set()
    if entity_id is not None:
        registries = _registry_facts(lib, entity_id, visible)
        if entity:
            old_parts = set().union(*registries.values()) if registries \
                else set()
        else:
            old_parts = set(registries.get(_registry_predicate(path_str),
                                           []))

    # section lineage is keyed on the heading slug: a reordered section
    # keeps its original predicate (and its version history) instead of
    # being retracted and re-added under a new number
    if old_parts:
        slug_pool: dict[str, list[str]] = {}
        for old in sorted(old_parts):
            slug = _section_slug(old)
            if slug:
                slug_pool.setdefault(slug, []).append(old)
        used: set[str] = set()
        for part in prepared:
            slug = _section_slug(part[0])
            if slug is None:
                continue
            if part[0] in old_parts:
                used.add(part[0])
                continue
            pool = [p for p in slug_pool.get(slug, []) if p not in used]
            if pool:
                part[0] = pool[0]
                used.add(pool[0])

    present = {predicate for predicate, _, text, _ in prepared
               if text.strip()}
    # Parts this document had but this file no longer contains are
    # retracted (reason recorded), never silently dropped. Scope: this
    # path's registry, or the whole document for an explicit entity=
    # continuation. All inside the same transaction as the replacements.
    if entity_id is not None:
        active = {f["predicate"]: f["id"]
                  for f in lib.current_facts(branch, entity_id=entity_id)}
        for predicate in sorted(old_parts - present):
            fact_id = active.get(predicate)
            if fact_id is not None:
                lib.retract_fact(fact_id, reason="removed_from_document",
                                 actor=actor)
                report["retracted"].append(predicate)

    part_report = _store_parts(
        lib, name, [(p, t, x) for p, t, x, _ in prepared], branch, actor)
    report.update({k: v for k, v in part_report.items()
                   if k not in ("entity", "retracted")})

    # bookkeeping: the path registry and the path list itself
    _set_fact_value(lib, name, _registry_predicate(path_str),
                    sorted(present), branch, actor)
    paths = sorted(set(known_paths) | {path_str})
    _set_fact_value(lib, name, "document_path", paths, branch, actor)
    return report


def import_document(lib, path: str | Path, branch: str = "main",
                    actor: str | None = None,
                    entity: str | None = None) -> dict:
    """Extract and store in one call (see extract_document/store_import
    for the two phases; callers that want zero writes on parse failure
    should run the phases separately around branch creation)."""
    path = Path(path)
    doc_title, parts = extract_document(path)
    return store_import(lib, path, doc_title, parts, branch=branch,
                        actor=actor or f"{path.suffix[1:]}-importer",
                        entity=entity)


def import_pdf(lib, path: str | Path, branch: str = "main",
               actor: str = "pdf-importer",
               entity: str | None = None) -> dict:
    """Import a PDF, one source and one fact per page."""
    doc_title, parts = extract_pdf(path)
    return store_import(lib, path, doc_title, parts, branch=branch,
                        actor=actor, entity=entity)


def import_docx(lib, path: str | Path, branch: str = "main",
                actor: str = "docx-importer",
                entity: str | None = None) -> dict:
    """Import a DOCX, one source and one fact per heading section."""
    doc_title, parts = extract_docx(path)
    return store_import(lib, path, doc_title, parts, branch=branch,
                        actor=actor, entity=entity)


def anchor_identity(lib, staged_name: str, branch: str,
                    actor: str = "import-review") -> tuple[str, str | None]:
    """Resolve a staged document's entity against MAIN at confirm time.

    Two staged imports of same-title documents each see the title free
    (identity is branch-scoped at import time), so the entity must be
    revalidated when the human confirms: if main already anchors a
    DIFFERENT path under that name, the confirmed document is
    disambiguated - exactly as a direct import would be - instead of
    conflating two documents into one entity. Returns the main-side
    entity name and an identity note when it differs. The document's
    bookkeeping (document_path, part registries) is asserted onto main
    under that name, so later imports recognise the confirmed document.
    """
    paths: list[str] = []
    entity_id = lib.resolve_entity(staged_name)
    if entity_id is not None:
        rows = lib._rows(
            "SELECT value FROM facts WHERE entity_id = ?"
            " AND predicate = 'document_path' AND branch = ?"
            " AND status = 'active' AND superseded_at IS NULL"
            " ORDER BY recorded_at DESC",
            (entity_id, branch))
        if rows:
            paths = json.loads(rows[0]["value"])

    note = None
    name = staged_name
    if paths:
        path_str = paths[0]
        main_id = lib.resolve_entity(name)
        known = _known_paths(lib, main_id, ("main",))
        if main_id is not None and known and path_str not in known:
            # main's entity of this name is a DIFFERENT document
            stem = Path(path_str).name
            digest = hashlib.sha1(path_str.encode()).hexdigest()[:6]
            for candidate in (f"{staged_name} ({stem})",
                              f"{staged_name} ({stem} #{digest})"):
                cand_id = lib.resolve_entity(candidate)
                cand_known = _known_paths(lib, cand_id, ("main",))
                if cand_id is None or not cand_known \
                        or path_str in cand_known:
                    note = (
                        f"{staged_name!r} on main is a different document "
                        f"(imported from {known}); this confirmation uses "
                        f"{candidate!r} so the two documents stay distinct.")
                    name = candidate
                    break

    # anchor the bookkeeping on main under the resolved name
    if entity_id is not None:
        rows = lib._rows(
            "SELECT predicate, value, valid_from FROM facts"
            " WHERE entity_id = ? AND branch = ? AND status = 'active'"
            " AND superseded_at IS NULL",
            (entity_id, branch))
        for row in rows:
            pred = row["predicate"]
            if pred != "document_path" and \
                    not pred.startswith("document_parts_"):
                continue
            value = json.loads(row["value"])
            existing = lib.value_of(name, pred)
            if existing["status"] == "value":
                if existing["value"] == value:
                    continue
                merged = sorted(set(existing["value"]) | set(value)) \
                    if pred == "document_path" else value
                lib.correct_fact(existing["fact_id"], merged,
                                 valid_from=row["valid_from"], actor=actor)
            else:
                lib.assert_fact(name, pred, value, row["valid_from"],
                                actor=actor)
    return name, note
