"""USGS earthquake feed connector - real public data with real revisions.

Source: https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_day.geojson
The USGS earthquake feeds are free, need no API key, and USGS data is in
the public domain (US government work). Credit: U.S. Geological Survey.

Why this feed fits the library: USGS routinely REVISES an event's
magnitude, depth and place after the first automatic report. Re-running
the ingest turns those revisions into real corrections with real
provenance - every value traces back to the feed version that stated it.

Modeling choices:
- Identity is the stable USGS event ID alone. Place is a FACT, so a
  place revision corrects the fact instead of forking a stale entity.
- One source per event per REVISION (the feed's ``updated`` marker),
  holding the full feature JSON; every fact's excerpt is a verbatim
  span of it. Unchanged events add no facts and no sources.
- Features with missing or mistyped required fields are skipped and
  listed in the report - explicit, never silent.

Two clocks, for real: valid time is the earthquake's own timestamp from
the feed; recorded time is when the ingest ran.

Fetching is bounded by connectors._fetch (https + host allowlist +
size cap + timeout).
"""
from __future__ import annotations

import json

from ._fetch import fetch_json

ALL_DAY_URL = ("https://earthquake.usgs.gov/earthquakes/feed/v1.0/"
               "summary/all_day.geojson")
ALLOWED_HOSTS = ("usgs.gov",)


def fetch_feed(url: str = ALL_DAY_URL, timeout: int = 30) -> dict:
    """Download and parse a USGS GeoJSON feed (bounded: see _fetch)."""
    return fetch_json(url, ALLOWED_HOSTS, timeout)


def entity_name(event_id: str, place: str | None = None) -> str:
    """Stable identity: the event ID alone. ``place`` is accepted for
    backward compatibility and ignored - a revised place is a fact
    correction, not a new entity."""
    return f"USGS event {event_id}"


def _validate_feature(feature: dict) -> list[str]:
    """Problems with one feature, or [] when it is ingestible."""
    problems = []
    props = feature.get("properties") or {}
    if not feature.get("id"):
        problems.append("missing id")
    if not isinstance(props.get("mag"), (int, float)):
        problems.append("missing/invalid mag")
    if not props.get("place"):
        problems.append("missing place")
    if not isinstance(props.get("time"), (int, float)):
        problems.append("missing/invalid time")
    coords = (feature.get("geometry") or {}).get("coordinates")
    if not (isinstance(coords, list) and len(coords) >= 3
            and all(isinstance(c, (int, float)) for c in coords[:3])):
        problems.append("missing/invalid geometry.coordinates")
    return problems


def _desired_facts(feature: dict) -> list[tuple[str, object, str]]:
    """(predicate, value, verbatim-excerpt) for one validated feature.

    Excerpts are spans of ``json.dumps(feature, sort_keys=True)`` - the
    exact source content stored - so evidence stays verifiable.
    """
    props = feature["properties"]
    coords = feature["geometry"]["coordinates"]
    return [
        ("magnitude", props["mag"], f'"mag": {json.dumps(props["mag"])}'),
        ("place", props["place"], f'"place": {json.dumps(props["place"])}'),
        ("depth_km", coords[2],
         f'"coordinates": {json.dumps(coords)}'),
        ("tsunami_flag", props.get("tsunami"),
         f'"tsunami": {json.dumps(props.get("tsunami"))}'),
    ]


def ingest_feed(lib, feed: dict, fetched_at: str,
                actor: str = "usgs-connector") -> dict:
    """Load one fetched feed into memory.

    Facts whose values are unchanged are left alone (and create no
    sources); changed values become corrections backed by the new
    revision's source. ``fetched_at`` is recorded in the source title
    as provenance text; the library's own clock records the ingest.
    """
    from datetime import datetime, timezone

    def iso(ms_epoch: float) -> str:
        return (datetime.fromtimestamp(ms_epoch / 1000, tz=timezone.utc)
                .strftime("%Y-%m-%dT%H:%M:%S"))

    report = {"events": 0, "new": [], "unchanged": 0, "corrected": [],
              "skipped": []}
    sources = {s["title"]: s for s in lib.sources() if not s["deleted"]}

    for feature in feed.get("features", []):
        problems = _validate_feature(feature)
        if problems:
            report["skipped"].append(
                {"id": feature.get("id"), "problems": problems})
            continue
        report["events"] += 1
        props = feature["properties"]
        entity = entity_name(feature["id"])
        event_time = iso(props["time"])

        desired = [(p, v, e) for p, v, e in _desired_facts(feature)
                   if v is not None]
        changed = []
        for predicate, value, excerpt in desired:
            current = lib.value_of(entity, predicate)
            if current["status"] == "value" and current["value"] == value:
                continue
            changed.append((predicate, value, excerpt, current))
        if not changed:
            report["unchanged"] += 1
            continue

        # At least one value moved: this is a new revision of the event.
        content = json.dumps(feature, sort_keys=True)
        title = (f"USGS event {feature['id']} rev {props.get('updated')} "
                 f"(fetched {fetched_at})")
        source = sources.get(title)
        if source is None or source["content"] != content:
            source_id = lib.add_source(title, content, actor=actor)
            sources[title] = {"id": source_id, "content": content}
        else:
            source_id = source["id"]

        for predicate, value, excerpt, current in changed:
            if current["status"] == "value":
                lib.correct_fact(current["fact_id"], value,
                                 valid_from=event_time,
                                 source_id=source_id, excerpt=excerpt,
                                 actor=actor)
                report["corrected"].append(
                    {"entity": entity, "predicate": predicate,
                     "old": current["value"], "new": value})
            else:
                lib.assert_fact(entity, predicate, value, event_time,
                                source_id=source_id, excerpt=excerpt,
                                actor=actor)
                report["new"].append({"entity": entity,
                                      "predicate": predicate})
    return report
