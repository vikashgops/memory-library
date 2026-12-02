"""GitHub Status connector - real incident history from a public feed.

Source: https://www.githubstatus.com/api/v2/incidents.json (Statuspage
API v2). The feed is free and unauthenticated; incident updates carry
GitHub's own status progression and timestamps.

Modeling: an incident's updates are a TIMELINE, not corrections of one
current value. Each update becomes its own active fact whose valid
window runs from the update's created_at to the next update's
created_at (the latest update stays open-ended). That keeps historical
valid-time questions answerable ("what was the status at 20:25Z?" ->
"investigating") and never manufactures a conflict: sequential statuses
are a progression, not a disagreement.

``up_to`` replays only the first N updates (oldest first), which is how
the demo reproduces an earlier moment of a real incident; a later
ingest with more updates closes the previously open window instead of
superseding it.

Components: the feed carries only the component's CURRENT reported
status, so it is recorded as ``component_status_reported`` - we do not
invent per-update component history.

Safety: the whole incident payload is validated BEFORE anything is
written, so a malformed record can never commit a partial timeline.
Fetching is bounded by connectors._fetch (https + host allowlist +
size cap + timeout).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from ._fetch import fetch_json

GITHUB_STATUS_URL = "https://www.githubstatus.com/api/v2/incidents.json"
ALLOWED_HOSTS = ("githubstatus.com", "statuspage.io")


def fetch_incidents(url: str = GITHUB_STATUS_URL, timeout: int = 30) -> dict:
    """Download the incidents feed (bounded: see connectors._fetch)."""
    return fetch_json(url, ALLOWED_HOSTS, timeout)


def find_incident(feed: dict, incident_id: str) -> dict | None:
    for inc in feed.get("incidents", []):
        if inc.get("id") == incident_id:
            return inc
    return None


def entity_name(incident: dict) -> str:
    return f"{incident['name']} ({incident['id']})"


def _parse_ts(text: str) -> datetime:
    """Parse a timestamp to an aware UTC datetime; naive means UTC."""
    dt = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _validate_incident(incident: dict) -> None:
    """Reject a malformed payload BEFORE any write - listing every
    problem, not just the first - so ingest never leaves a partial,
    plausible-looking timeline."""
    problems = []
    if not incident.get("id"):
        problems.append("missing id")
    if not incident.get("name"):
        problems.append("missing name")
    updates = incident.get("incident_updates") or []
    if not updates:
        problems.append("no incident_updates")
    for i, upd in enumerate(updates):
        if not upd.get("status"):
            problems.append(f"update {i}: missing status")
        try:
            _parse_ts(upd.get("created_at"))
        except (TypeError, ValueError):
            problems.append(
                f"update {i}: unparseable created_at "
                f"{upd.get('created_at')!r}")
    if problems:
        raise ValueError(
            "invalid incident payload: " + "; ".join(problems))


def _update_key(incident_id: str, upd: dict) -> str:
    """Stable provider identity of an update: its own id when present
    (Statuspage updates carry one), else its timestamp."""
    return upd.get("id") or f"ts:{upd['created_at']}"


def _update_content(incident: dict, upd: dict) -> str:
    return json.dumps(
        {"incident_id": incident["id"], "incident_name": incident["name"],
         "update_id": upd.get("id"),
         "status": upd["status"], "body": upd.get("body"),
         "created_at": upd["created_at"]}, sort_keys=True)


def _update_title(incident_id: str, key: str, content: str) -> str:
    revision = hashlib.sha1(content.encode()).hexdigest()[:10]
    return f"GitHub Status update {incident_id}/{key} rev {revision}"


def _title_key(incident_id: str, title: str) -> str | None:
    prefix = f"GitHub Status update {incident_id}/"
    if not title.startswith(prefix):
        return None
    rest = title[len(prefix):]
    return rest.split(" rev ", 1)[0]


def _same_instant(a: str, b: str) -> bool:
    return _parse_ts(a) == _parse_ts(b)


def ingest_incident(lib, incident: dict, fetched_at: str,
                    up_to: int | None = None,
                    actor: str = "statuspage-connector") -> dict:
    """Replay an incident's updates into memory, oldest first.

    One source per update (its own JSON), created only when the update
    is new to memory - re-ingesting a known incident adds no facts and
    no sources. ``fetched_at`` is recorded in the component evidence as
    provenance text; the library's own clock records when ingest ran.
    """
    _validate_incident(incident)
    updates = sorted(incident["incident_updates"],
                     key=lambda u: u["created_at"])
    if up_to is not None:
        updates = updates[:up_to]
    entity = entity_name(incident)
    sources = {s["title"]: s for s in lib.sources() if not s["deleted"]}
    # map each live incident_status fact to its update's stable key, via
    # the title of the source that backs it
    by_key: dict[str, dict] = {}
    for row in lib.fact_history(entity, "incident_status"):
        if row["status"] != "active" or row["superseded_at"] is not None:
            continue
        source = lib.get_source(row["source_id"]) if row["source_id"] else None
        key = source and _title_key(incident["id"], source["title"])
        if key:
            by_key[key] = row
    report = {"entity": entity, "updates_ingested": 0, "statuses": [],
              "unchanged": 0, "reconciled": []}

    def source_for(title: str, content: str) -> str:
        source = sources.get(title)
        if source is None or source["content"] != content:
            source_id = lib.add_source(title, content, actor=actor)
            sources[title] = {"id": source_id, "content": content}
            return source_id
        return source["id"]

    for i, upd in enumerate(updates):
        key = _update_key(incident["id"], upd)
        valid_from = upd["created_at"]
        valid_to = (updates[i + 1]["created_at"]
                    if i + 1 < len(updates) else None)
        status = upd["status"]
        content = _update_content(incident, upd)
        excerpt = f'"status": {json.dumps(status)}'
        row = by_key.get(key)
        if row is None:
            source_id = source_for(_update_title(incident["id"], key,
                                                 content), content)
            lib.assert_fact(entity, "incident_status", status, valid_from,
                            valid_to=valid_to, source_id=source_id,
                            excerpt=excerpt, actor=actor)
            report["updates_ingested"] += 1
        else:
            same_value = row["value"] == status
            same_start = _same_instant(row["valid_from"], valid_from)
            same_end = (row["valid_to"] is None and valid_to is None) or (
                row["valid_to"] is not None and valid_to is not None
                and _same_instant(row["valid_to"], valid_to))
            row_source = lib.get_source(row["source_id"])
            same_content = row_source["content"] == content
            if same_value and same_start and same_end and same_content:
                report["unchanged"] += 1
                continue
            # The provider edited the update (status, timestamp or body):
            # reconcile the SAME fact - no forked stale twin, and the
            # correction chain preserves the earlier belief. Edited body
            # or timestamps get fresh evidence (a new revision source).
            source_id = (row["source_id"] if same_content else
                         source_for(_update_title(incident["id"], key,
                                                  content), content))
            if same_value:
                lib.correct_fact(row["id"], valid_from=valid_from,
                                 valid_to=valid_to, source_id=source_id,
                                 excerpt=excerpt, actor=actor)
            else:
                lib.correct_fact(row["id"], status, valid_from=valid_from,
                                 valid_to=valid_to, source_id=source_id,
                                 excerpt=excerpt, actor=actor)
            report["reconciled"].append(key)
        report["statuses"].append((valid_from, status))

    _ingest_components(lib, incident, fetched_at, actor)
    return report


def _ingest_components(lib, incident: dict, fetched_at: str,
                       actor: str) -> None:
    """Record each component's currently reported status (see module
    docstring for why this is not a per-update history)."""
    for comp in incident.get("components", []):
        if not comp.get("name") or not comp.get("status"):
            continue
        pred = "component_status_reported"
        existing = lib.value_of(comp["name"], pred)
        if existing["status"] == "value" \
                and existing["value"] == comp["status"]:
            continue  # unchanged: no new fact, no new source
        content = json.dumps(
            {"incident_id": incident["id"], "component": comp["name"],
             "status": comp["status"], "fetched_at": fetched_at},
            sort_keys=True)
        source_id = lib.add_source(
            f"GitHub Status incident {incident['id']} component record "
            f"({comp['name']}, fetched {fetched_at})", content, actor=actor)
        excerpt = f'"status": {json.dumps(comp["status"])}'
        if existing["status"] == "value":
            lib.correct_fact(existing["fact_id"], comp["status"],
                             valid_from=fetched_at, source_id=source_id,
                             excerpt=excerpt, actor=actor)
        else:
            lib.assert_fact(comp["name"], pred, comp["status"], fetched_at,
                            source_id=source_id, excerpt=excerpt,
                            actor=actor)
