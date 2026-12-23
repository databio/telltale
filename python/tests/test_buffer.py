"""The buffer that feeds the store: bounds, retries, the background flusher (no database)."""

import os
import threading

from telltale import buffer as buffer_mod
from telltale.buffer import MAX_ATTEMPTS, Buffer, backoff


class FakeStore:
    """Counts what it is given; `down` makes every write fail like an unreachable database."""

    def __init__(self):
        self.rows, self.down, self.pruned, self.feedback = [], False, 0, self
        self.got = threading.Event()

    def write(self, rows):
        if self.down:
            raise RuntimeError("db down")
        self.rows += rows
        self.got.set()

    write_events = write_rollups = write

    def prune(self, days, archive_days=0):
        self.pruned += 1


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def test_backoff_doubles_up_to_a_minute():
    assert [backoff(n) for n in (1, 2, 5, 6, 7, 20)] == [2, 4, 32, 60, 60, 60]


def test_buffer_bound_drops_oldest():
    store = FakeStore()
    b = Buffer(store, flush_seconds=3600, max_records=3)
    for i in range(5):
        b.add_event({"i": i})
    b.stop()
    assert [e["i"] for e in store.rows] == [2, 3, 4] and b.dropped == 2


def test_failed_batch_is_kept_and_retried_after_backoff():
    store, clock = FakeStore(), Clock()
    b = Buffer(store, flush_seconds=3600, clock=clock)
    store.down = True
    b.add_event({"i": 1})
    b.flush()  # never raises
    assert (b.pending, b.dropped) == (1, 0)
    store.down = False
    b.add_event({"i": 2})
    b.flush()  # still inside the backoff window: queued without a try
    assert b.pending == 2 and store.rows == []
    clock.now += backoff(1)
    b.add_event({"i": 3})
    b.flush()
    assert (b.pending, b.dropped) == (0, 0) and [r["i"] for r in store.rows] == [
        1,
        2,
        3,
    ]  # oldest first
    b.stop()


def test_overflow_and_exhausted_retries_count_as_dropped(monkeypatch):
    monkeypatch.setattr(buffer_mod, "MAX_PENDING", 3)
    store, clock = FakeStore(), Clock()
    store.down = True
    b = Buffer(store, flush_seconds=3600, clock=clock)
    for i in range(5):
        b.add_event({"i": i})
        b.flush()
    assert (b.pending, b.dropped) == (3, 2)  # too many waiting: the oldest go
    for _ in range(MAX_ATTEMPTS + 1):
        clock.now += 60
        b.flush()
    assert (b.pending, b.dropped) == (2, 3)  # the oldest batch ran out of attempts
    store.down = False
    clock.now += 60
    b.flush()
    assert (b.pending, b.dropped) == (0, 3) and [r["i"] for r in store.rows] == [3, 4]
    b.stop()


def test_flusher_writes_in_the_background():
    store = FakeStore()
    b = Buffer(store, flush_seconds=0.01)
    b.add_event({"i": 1})  # the first record starts the flusher
    assert store.got.wait(10) and store.rows == [{"i": 1}]
    b.stop()


def test_flusher_restarts_in_a_forked_child():
    """gunicorn --preload forks after the buffer exists: the child needs its own flusher, without the parent's rows."""
    store = FakeStore()
    b = Buffer(store, flush_seconds=3600)
    b.add_event({"i": "parent"})  # starts the parent's flusher; the row waits
    pid = os.fork()
    if pid == 0:
        b.flush_seconds = 0.01
        b.add_event({"i": "child"})
        os._exit(0 if store.got.wait(10) and store.rows == [{"i": "child"}] else 1)
    assert os.waitpid(pid, 0)[1] == 0
    b.stop()
    assert store.rows == [{"i": "parent"}]


def test_prune_runs_once_a_day():
    store, clock = FakeStore(), Clock()
    b = Buffer(store, flush_seconds=3600, retention_days=90, clock=clock)
    b.tick(), b.tick()
    assert store.pruned == 1
    clock.now += 86400
    b.tick()
    assert store.pruned == 2
    off = Buffer(FakeStore(), flush_seconds=3600, retention_days=0, clock=clock)
    off.tick()
    assert off.store.pruned == 0
