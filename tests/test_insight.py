"""what_if dry runs and the integrity audit."""

import pytest

from memorylib import ManualClock, MemoryLibrary, NotFound, MemoryLibError


def test_replay_preserves_actor():
    lib = MemoryLibrary(clock=ManualClock())
    s = lib.add_source("a", "Alpha 40", actor="alice")
    lib.assert_fact("A", "x", 1, "2026-03-01", source_id=s, excerpt="Alpha 40",
                    actor="bob")
    assert [e["actor"] for e in lib.events()] == ["alice", "system", "bob"]
    assert lib.replay().snapshot() == lib.snapshot()
    assert [e["actor"] for e in lib.replay().events()] == ["alice", "system", "bob"]


def test_what_if_delete_source_reports_breakage_and_changes_nothing(budget_lib):
    lib, src, total = budget_lib["lib"], budget_lib["source"], budget_lib["total"]
    before = lib.snapshot()
    report = lib.what_if("delete_source", src)
    assert lib.snapshot() == before  # real store untouched
    assert report["changes_store"] is False
    assert len(report["facts_retracted"]) == 3
    changed = {c["id"]: c for c in report["conclusions_changed"]}
    assert changed[total["id"]]["before"]["status"] == "valid"
    assert changed[total["id"]]["after"]["status"] != "valid"
    # the preview matches the real thing
    lib.delete_source(src)
    assert lib.get_conclusion(total["id"])["status"] == changed[total["id"]]["after"]["status"]
    assert lib.check_integrity() == []


def test_what_if_only_flags_what_actually_rests_on_the_target(budget_lib):
    lib = budget_lib["lib"]
    other = lib.add_source("other", "Delta 5")
    lib.assert_fact("Team Delta", "budget", 5, "2026-03-01",
                    source_id=other, excerpt="Delta 5")
    report = lib.what_if("delete_source", other)
    assert report["conclusions_changed"] == []  # total never used Delta
    assert len(report["facts_retracted"]) == 1


def test_what_if_retract_fact(budget_lib):
    lib = budget_lib["lib"]
    fid = budget_lib["facts"]["Team Beta"]
    report = lib.what_if("retract_fact", fid)
    assert report["facts_retracted"] == [fid]
    assert lib.get_fact(fid)["status"] == "active"


def test_what_if_purge_lists_removed_facts_and_entities():
    lib = MemoryLibrary(clock=ManualClock())
    s = lib.add_source("private", "Zed salary 99")
    f = lib.assert_fact("Zed", "salary", 99, "2026-03-01", source_id=s,
                        excerpt="Zed salary 99")
    report = lib.what_if("purge_source", s)
    assert f in report["facts_removed"]
    assert lib.get_fact(f) is not None
    assert lib.check_integrity() == []


def test_what_if_unknown_targets_and_operations():
    lib = MemoryLibrary(clock=ManualClock())
    with pytest.raises(NotFound):
        lib.what_if("delete_source", "src-nope")
    with pytest.raises(NotFound):
        lib.what_if("retract_fact", "f-nope")
    with pytest.raises(MemoryLibError):
        lib.what_if("drop_table", "x")
    s = lib.add_source("t", "x 1")
    lib.delete_source(s)
    with pytest.raises(NotFound):
        lib.what_if("delete_source", s)


def test_what_if_sees_conflict_closing():
    lib = MemoryLibrary(clock=ManualClock())
    s1 = lib.add_source("one", "v 1")
    s2 = lib.add_source("two", "v 2")
    lib.assert_fact("E", "p", 1, "2026-03-01", source_id=s1, excerpt="v 1")
    lib.assert_fact("E", "p", 2, "2026-03-01", source_id=s2, excerpt="v 2")
    assert len(lib.conflicts(open_only=True)) == 1
    report = lib.what_if("delete_source", s2)
    assert report["conflicts_closed"] == 1
    assert len(lib.conflicts(open_only=True)) == 1


def test_integrity_clean_on_demo_style_store(budget_lib):
    assert budget_lib["lib"].check_integrity() == []


def test_integrity_detects_tampering(budget_lib):
    lib = budget_lib["lib"]
    lib.conn.execute("UPDATE facts SET excerpt = 'Nonsense 1' WHERE source_id = ?",
                     (budget_lib["source"],))
    lib.conn.commit()
    problems = lib.check_integrity()
    assert any("excerpt is not in source" in p for p in problems)
    assert any("replay differs" in p for p in problems)


def test_integrity_detects_dangling_support_and_double_conflict(budget_lib):
    lib = budget_lib["lib"]
    lib.conn.execute("DELETE FROM facts WHERE id = ?",
                     (budget_lib["facts"]["Team Alpha"],))
    lib.conn.commit()
    assert any("missing fact" in p for p in lib.check_integrity(replay=False))
