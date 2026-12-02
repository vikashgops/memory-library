"""Crash and concurrency tests: kill -9 mid-write, hammer from threads."""

import os
import signal
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from memorylib import MemoryLibrary

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

WRITER = textwrap.dedent("""
    import sys
    sys.path.insert(0, {root!r})
    from memorylib import MemoryLibrary
    lib = MemoryLibrary({db!r})
    s = lib.add_source("bulk", "reading 1 units " * 50)
    print("ready", flush=True)
    i = 0
    while True:
        e = f"E{{i % 40}}"
        f = lib.assert_fact(e, "p", i % 7, "2026-03-01", source_id=s,
                            excerpt="reading 1")
        if i % 5 == 0:
            lib.correct_fact(f, (i + 1) % 7)
        if i % 17 == 0:
            lib.derive("count_facts", {{}})
        i += 1
        print(i, flush=True)
""")


@pytest.mark.parametrize("delay", [0.15, 0.4, 0.9])
def test_kill_minus_nine_mid_write_leaves_a_consistent_store(tmp_path, delay):
    db = str(tmp_path / "crash.db")
    proc = subprocess.Popen(
        [sys.executable, "-c", WRITER.format(root=ROOT, db=db)],
        stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "ready"
    time.sleep(delay)
    os.kill(proc.pid, signal.SIGKILL)
    out = proc.stdout.read().split()
    proc.wait()
    acknowledged = int(out[-1]) if out else 0
    lib = MemoryLibrary(db)
    assert lib.check_integrity() == []
    # every write the process acknowledged before dying is still there
    asserted = len(lib.events("fact.asserted"))
    assert asserted >= acknowledged
    # and the store keeps working after recovery
    lib.assert_fact("after-crash", "p", 1, "2026-03-01")
    assert lib.check_integrity() == []


def test_many_threads_writing_one_library_stay_consistent(tmp_path):
    lib = MemoryLibrary(str(tmp_path / "threads.db"))
    s = lib.add_source("shared", "reading 1 units " * 20)
    errors = []

    def worker(n):
        try:
            for i in range(60):
                f = lib.assert_fact(f"T{n}", "p", i % 5, "2026-03-01",
                                    source_id=s, excerpt="reading 1")
                if i % 4 == 0:
                    lib.correct_fact(f, (i + 1) % 5)
                if i % 10 == 0:
                    lib.derive("count_facts", {})
        except Exception as exc:  # noqa: BLE001 - surface anything
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(lib.events("fact.asserted")) == 12 * 60
    seqs = [e["seq"] for e in lib.events()]
    assert seqs == list(range(1, len(seqs) + 1))
    assert lib.check_integrity() == []


def test_threads_mixing_reads_deletes_and_what_if(tmp_path):
    lib = MemoryLibrary(str(tmp_path / "mixed.db"))
    sources = [lib.add_source(f"s{i}", "reading 1 units " * 5) for i in range(20)]
    for i, s in enumerate(sources):
        lib.assert_fact(f"E{i}", "p", i, "2026-03-01", source_id=s,
                        excerpt="reading 1")
    lib.derive("sum_values", {"entities": [f"E{i}" for i in range(20)],
                              "predicate": "p"})
    errors = []

    def deleter(chunk):
        try:
            for s in chunk:
                lib.delete_source(s)
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    def reader():
        try:
            for _ in range(30):
                lib.current_facts()
                lib.conclusions(include_closed=True)
                lib.search("reading")
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    ts = [threading.Thread(target=deleter, args=(sources[i::4],)) for i in range(4)]
    ts += [threading.Thread(target=reader) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert errors == []
    assert all(s["deleted"] for s in lib.sources())
    assert lib.check_integrity() == []
