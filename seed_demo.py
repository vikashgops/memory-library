"""Seed the demo UI with the synthetic incident scenario.

Run this before starting the API server if you want the UI to open with
the incident story already loaded (conflict open, conclusions derived):

    python3 seed_demo.py
    uvicorn api.main:app --reload
    # open http://127.0.0.1:8000/

All data is synthetic - a fictional incident, no real company or
customer data. The script recreates memory.db from scratch.
"""
import argparse
import sys
from pathlib import Path

from memorylib import ManualClock, MemoryLibrary

DB = Path(__file__).resolve().parent / "memory.db"
SVC = "payments-api"


def main():
    parser = argparse.ArgumentParser(
        description="Seed the demo UI with the synthetic incident scenario.")
    parser.add_argument("--db", default=str(DB),
                        help="database file to seed (default: memory.db "
                             "next to this script)")
    parser.add_argument("--yes", action="store_true",
                        help="overwrite an existing database without asking")
    args = parser.parse_args()

    db = Path(args.db)
    if db.exists():
        if not args.yes:
            if sys.stdin.isatty():
                answer = input(
                    f"{db} exists and will be DELETED and recreated. "
                    "Continue? [y/N] ")
                if answer.strip().lower() not in ("y", "yes"):
                    print("Aborted - existing data kept.")
                    return
            else:
                sys.exit(
                    f"{db} exists. Re-run with --yes to overwrite it, "
                    "or pass --db PATH to seed a different file.")
        db.unlink()

    clock = ManualClock("2026-11-10T09:00:00")
    lib = MemoryLibrary(str(db), clock=clock)

    # 09:00 - normal morning: deploy log and runbook enter the memory
    deploy = lib.add_source(
        "Deploy log, 2026-11-10",
        "09:00 payments-api 2.14.2 deployed to prod; "
        "all health checks green.")
    runbook = lib.add_source(
        "Runbook: payments-api (rev 2.1)",
        "Owner: Priya Nair. Status: operational. "
        "Error budget remaining: 62%.")
    lib.assert_fact(SVC, "current_version", "2.14.2",
                    "2026-11-10T09:00:00", source_id=deploy,
                    excerpt="payments-api 2.14.2 deployed to prod")
    lib.assert_fact(SVC, "status", "operational", "2026-11-10T09:00:00",
                    source_id=runbook, excerpt="Status: operational")
    lib.assert_fact(SVC, "owner", "Priya Nair", "2026-11-10T09:00:00",
                    source_id=runbook, excerpt="Owner: Priya Nair")

    # 14:02 - the incident starts
    clock.set("2026-11-10T14:02:00")
    update1 = lib.add_source(
        "Status page update #1 (14:02)",
        "payments-api elevated 5xx rates since 14:02. Status: degraded. "
        "Investigating.")
    lib.correct_fact(lib.value_of(SVC, "status")["fact_id"], "degraded",
                     source_id=update1, excerpt="Status: degraded")

    # derived conclusions so the proof/conflict panels are populated
    lib.derive("latest_value", {"entity": SVC, "predicate": "current_version"})
    lib.derive("latest_value", {"entity": SVC, "predicate": "status"})

    # 14:18/14:20 - the deploy feed and the status page disagree
    clock.set("2026-11-10T14:18:00")
    deploy_log2 = lib.add_source(
        "Deploy log entry (14:18)",
        "14:18 rollback executed: payments-api rolled back to 2.14.0; "
        "health checks green.")
    lib.create_branch("deploy-feed")
    feed_version = lib.value_of(SVC, "current_version",
                                branch="deploy-feed")["fact_id"]
    lib.correct_fact(feed_version, "2.14.0", source_id=deploy_log2,
                     excerpt="payments-api rolled back to 2.14.0",
                     actor="deploy-bot")
    clock.set("2026-11-10T14:20:00")
    update2 = lib.add_source(
        "Status page update #2 (14:20)",
        "Root cause found in 2.14.2 config push; hotfix applied, "
        "2.14.2 still serving. Rollback on hold.")
    lib.correct_fact(lib.value_of(SVC, "current_version")["fact_id"],
                     "2.14.2", source_id=update2,
                     excerpt="2.14.2 still serving")
    lib.merge_branch("deploy-feed")

    print("Seeded", db)
    print("Try in the UI:  what is current_version of payments-api")
    print("                history of status of payments-api")


if __name__ == "__main__":
    main()
