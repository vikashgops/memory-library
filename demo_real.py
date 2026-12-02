#!/usr/bin/env python3
"""Demo the library against REAL public data.

Fetches live public feeds (no API key, no account) and loads them into
a Memory Library database with full provenance:

- USGS earthquakes, past day (public domain US government data):
  https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_day.geojson
- GitHub Status incident history:
  https://www.githubstatus.com/api/v2/incidents.json

Re-running the script is safe: unchanged data adds nothing, revisions
become corrections. Fetching is bounded (https, host allowlist, size
cap, timeout - see memorylib/connectors/_fetch.py).

Usage:
    python3 demo_real.py --db real_memory.db
    python3 demo_real.py --db real_memory.db --file usgs.json      # offline
    python3 demo_real.py --db real_memory.db --incident 1h2wbly1y72t
    python3 demo_real.py --db real_memory.db --usgs-only
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone

from memorylib import MemoryLibrary
from memorylib.connectors import statuspage, usgs


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="real_memory.db",
                        help="database file (created if missing)")
    parser.add_argument("--file", help="read the USGS feed from this JSON "
                                       "file instead of fetching live")
    parser.add_argument("--incident-file", metavar="PATH",
                        help="read the GitHub Status incidents feed from "
                             "this JSON file instead of fetching live")
    parser.add_argument("--incident", metavar="ID",
                        help="ingest only this GitHub Status incident id")
    parser.add_argument("--usgs-only", action="store_true")
    parser.add_argument("--status-only", action="store_true")
    args = parser.parse_args()

    lib = MemoryLibrary(args.db)
    fetched_at = _utcnow()
    did_something = False

    if not args.status_only:
        feed = (json.load(open(args.file)) if args.file
                else usgs.fetch_feed())
        report = usgs.ingest_feed(lib, feed, fetched_at)
        print(f"USGS: {report['events']} events - {len(report['new'])} new "
              f"facts, {len(report['corrected'])} corrections, "
              f"{report['unchanged']} unchanged, "
              f"{len(report['skipped'])} skipped")
        did_something = True

    # --file alone stays fully offline (no incident fetch); give
    # --incident-file to replay captured incidents alongside it
    incident_entities = []
    if not args.usgs_only and (args.incident_file or not args.file):
        feed = (json.load(open(args.incident_file)) if args.incident_file
                else statuspage.fetch_incidents())
        incidents = ([statuspage.find_incident(feed, args.incident)]
                     if args.incident else feed.get("incidents", [])[:5])
        incidents = [i for i in incidents if i]
        if args.incident and not incidents:
            print(f"incident {args.incident} not found in the feed",
                  file=sys.stderr)
            return 1
        for incident in incidents:
            report = statuspage.ingest_incident(lib, incident, fetched_at)
            incident_entities.append(report["entity"])
            print(f"GitHub Status: {report['entity']} - "
                  f"{report['updates_ingested']} updates ingested, "
                  f"{report['unchanged']} unchanged")
        did_something = True

    # real conclusions over the real facts, so the Conclusions panel and
    # its proof trees are populated out of the box. Each conclusion
    # recomputes when the facts it rests on change.
    for entity in incident_entities:
        c = lib.derive("latest_value",
                       {"entity": entity, "predicate": "incident_status"})
        print(f"derived latest incident_status for {entity!r}: "
              f"{c['value']!r} (conclusion {c['id']})")
    if not args.status_only:
        quakes = [e["name"] for e in lib.entities()
                  if e["name"].startswith("USGS event ")
                  and lib.value_of(e["name"], "magnitude")["status"]
                  == "value"]
        if quakes:
            c = lib.derive("max_value", {"entities": quakes,
                                         "predicate": "magnitude"})
            print(f"derived strongest event in the feed: "
                  f"{c['value']} (conclusion {c['id']}, "
                  f"{len(quakes)} events)")

    if not did_something:
        parser.error("nothing to do; see --help")
    print(f"loaded into {args.db} (feed fetched at {fetched_at})")
    print("serve the demo UI with: "
          f"MEMORY_DB={args.db} uvicorn api.main:app --port 8001")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
