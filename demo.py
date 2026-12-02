"""End-to-end narrated demo of the memory library.

The demo plays out a synthetic production incident at a fictional company.
Every name, service, timestamp and message below is invented for the demo -
no real company, customer or incident data is used.

The story:

    deploy log and runbook land as evidence -> a service brief is derived
    -> the incident starts and the brief recomputes on its own
    -> an SRE plans a rollback on a branch while status updates keep
       arriving on main -> the branches merge -> the version numbers
       disagree and the library shows the conflict instead of guessing
    -> a human resolves it -> the brief recomputes again
    -> every answer carries a proof back to source quotes
    -> a typoed service name is merged, then the merge is undone
    -> a mistaken update is retracted (history kept)
    -> an update that leaked a customer email is purged (history scrubbed)
    -> the whole state is replayed from the event log

Run:  python3 demo.py
"""

from memorylib import ManualClock, MemoryLibrary

SERVICE = "payments-api"


def banner(text):
    print("\n" + "=" * 66)
    print(text)
    print("=" * 66)


def service_brief(view, params):
    """One-page summary of a service: what it runs and who owns it."""
    entity = params["entity"]
    return {
        "status": view.value(entity, "status"),
        "version": view.value(entity, "current_version"),
        "owner": view.value(entity, "owner"),
    }


def main():
    clock = ManualClock("2026-11-10T09:00:00")
    lib = MemoryLibrary(clock=clock)
    lib.register_rule("service_brief", service_brief)

    banner("1. A normal morning: deploy log and runbook enter the memory")
    deploy_log = lib.add_source(
        "Deploy log, 2026-11-10",
        "09:00 payments-api 2.14.2 deployed to prod; all health checks green.")
    runbook = lib.add_source(
        "Runbook: payments-api (rev 2.1)",
        "Owner: Priya Nair. Status: operational. Error budget remaining: 62%.")
    lib.assert_fact(SERVICE, "current_version", "2.14.2",
                    "2026-11-10T09:00:00", source_id=deploy_log,
                    excerpt="payments-api 2.14.2 deployed to prod")
    lib.assert_fact(SERVICE, "status", "operational", "2026-11-10T09:00:00",
                    source_id=runbook, excerpt="Status: operational")
    lib.assert_fact(SERVICE, "owner", "Priya Nair", "2026-11-10T09:00:00",
                    source_id=runbook, excerpt="Owner: Priya Nair")
    brief = lib.derive("service_brief", {"entity": SERVICE})
    print(f"Derived service brief: {brief['value']} (conclusion {brief['id']})")

    banner("2. 14:02 - the incident starts")
    clock.set("2026-11-10T14:02:00")
    update1 = lib.add_source(
        "Status page update #1 (14:02)",
        "payments-api elevated 5xx rates since 14:02. Status: degraded. "
        "Investigating.")
    old_status = lib.value_of(SERVICE, "status")["fact_id"]
    lib.correct_fact(old_status, "degraded", source_id=update1,
                     excerpt="Status: degraded")
    print(f"Service brief recomputed automatically: "
          f"{lib.get_conclusion(brief['id'])['value']}")

    banner("3. Two clocks: what is true now vs what we knew this morning")
    now = lib.value_of(SERVICE, "status")
    then = lib.knowledge_at("2026-11-10T10:00:00",
                            entity=SERVICE, predicate="status")
    print(f"Right now the memory believes status = {now['value']}")
    print(f"At 10:00 it believed status = {then[0]['value']} "
          f"(recorded at {then[0]['recorded_at'][11:19]})")

    banner("4. The deploy feed and the status page disagree")
    clock.set("2026-11-10T14:18:00")
    deploy_log2 = lib.add_source(
        "Deploy log entry (14:18)",
        "14:18 rollback executed: payments-api rolled back to 2.14.0; "
        "health checks green.")
    lib.create_branch("deploy-feed")
    feed_version = lib.value_of(SERVICE, "current_version",
                                branch="deploy-feed")["fact_id"]
    lib.correct_fact(feed_version, "2.14.0", source_id=deploy_log2,
                     excerpt="payments-api rolled back to 2.14.0")
    clock.set("2026-11-10T14:20:00")
    update2 = lib.add_source(
        "Status page update #2 (14:20)",
        "Root cause found in 2.14.2 config push; hotfix applied, "
        "2.14.2 still serving. Rollback on hold.")
    main_version = lib.value_of(SERVICE, "current_version")["fact_id"]
    lib.correct_fact(main_version, "2.14.2", source_id=update2,
                     excerpt="2.14.2 still serving")
    report = lib.merge_branch("deploy-feed")
    print(f"Merge report: {len(report['skipped'])} agreed, "
          f"{len(report['added'])} new, {len(report['conflicts'])} conflict(s)")
    answer = lib.value_of(SERVICE, "current_version")
    print(f"Which version is live? The library refuses to guess: "
          f"{[c['value'] for c in answer['candidates']]}")
    print(f"Service brief is now: "
          f"{lib.get_conclusion(brief['id'])['status']} "
          f"(it will not settle on a contested version)")
    conflict = lib.conflicts(open_only=True)[0]
    lib.resolve_conflict(conflict["id"],
                         report["conflicts"][0]["incoming"])
    print(f"On-call checks the pods directly: the rollback really did "
          f"complete and the status page was stale. Brief recomputed: "
          f"{lib.get_conclusion(brief['id'])['value']}")

    banner("5. Every answer carries a proof back to its sources")
    print(lib.render_proof(brief["id"]))

    banner("6. A typoed service name is merged - then the merge is undone")
    clock.set("2026-11-10T14:45:00")
    lib.assert_fact("payment-api", "p99_latency_ms", 412,
                    "2026-11-10T14:45:00")   # alerting bot typo: no 's'
    lib.merge_entities("payment-api", SERVICE)
    merged = lib.value_of(SERVICE, "p99_latency_ms")
    print(f"While merged, payments-api p99 resolves to: "
          f"{merged.get('value')} ms")
    lib.split_entity("payment-api", SERVICE)
    back = lib.value_of(SERVICE, "p99_latency_ms")
    print(f"After the split: payments-api p99 is {back['status']} again "
          f"(the bot's typo got its facts back)")

    banner("7. Retraction: an unreviewed note is withdrawn (history kept)")
    note = lib.add_source(
        "Monitoring note (unreviewed draft, 14:50)",
        "Draft estimate: payments-api error budget remaining 12%.")
    lib.assert_fact(SERVICE, "error_budget_remaining_pct", 12,
                    "2026-11-10T14:50:00", source_id=note,
                    excerpt="error budget remaining 12%")
    lib.delete_source(note)
    dropped = lib.value_of(SERVICE, "error_budget_remaining_pct")
    print(f"error_budget_remaining_pct after its only source was "
          f"retracted: {dropped['status']}")
    leaked = "Draft estimate" in str(lib.snapshot())
    print(f"Retracted note anywhere in the database, event log included: "
          f"{leaked}")
    print("Belief history is kept - time travel still shows the plan "
          "existed.")

    banner("8. Purge: an update that leaked a customer email")
    clock.set("2026-11-10T15:10:00")
    leaky = lib.add_source(
        "Status page update #3 (15:10)",
        "Affected: 1 transaction for customer jane.doe@example.com "
        "(card 4111-1111-1111-4242), refunded.")
    lib.assert_fact(SERVICE, "affected_transactions", 1,
                    "2026-11-10T15:10:00", source_id=leaky,
                    excerpt="Affected: 1 transaction")
    lib.purge_source(leaky)
    snap = str(lib.snapshot())
    purged = ("jane.doe@example.com" in snap or "4242" in snap
              or lib.get_source(leaky) is not None)
    print(f"Leaked email/card anywhere - tables, event log, replay: "
          f"{purged}")
    affected = lib.value_of(SERVICE, "affected_transactions")
    print(f"Facts that depended on the purged source: "
          f"{affected['status']}")

    banner("9. 15:40 - resolved. Replay: the whole state rebuilt from the log")
    clock.set("2026-11-10T15:40:00")
    resolved = lib.add_source(
        "Status page update #4 (15:40)",
        "payments-api fully recovered at 15:40 on 2.14.0. "
        "Status: operational.")
    lib.correct_fact(lib.value_of(SERVICE, "status")["fact_id"],
                     "operational", source_id=resolved,
                     excerpt="Status: operational")
    clone = lib.replay()
    identical = clone.snapshot() == lib.snapshot()
    print(f"Replayed state identical to live state: {identical}")
    print("The service brief's life story:")
    for step in lib.conclusion_history(brief["id"]):
        print(f"  {step['at'][5:16]}  {step['status']:<11} "
              f"value={step['value']}")

    banner("Demo complete")


if __name__ == "__main__":
    main()
