import json

import pytest

from orchestrator.checkpoint import CheckpointError, CheckpointStore
from orchestrator.ratelimit import SlidingWindowLimiter, TokenBucket


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


# -- checkpoints -------------------------------------------------------

def test_checkpoint_round_trip(tmp_path):
    store = CheckpointStore(tmp_path)
    store.save("run-1", {"goal": "summarise", "step": 3})
    loaded = store.load("run-1")
    assert loaded.state == {"goal": "summarise", "step": 3}
    assert loaded.run_id == "run-1"


def test_checkpoint_overwrite_keeps_latest(tmp_path):
    store = CheckpointStore(tmp_path)
    store.save("run-1", {"step": 1})
    store.save("run-1", {"step": 2})
    assert store.load("run-1").state["step"] == 2
    assert store.list_runs() == ["run-1"]


def test_checkpoint_missing_raises(tmp_path):
    with pytest.raises(CheckpointError):
        CheckpointStore(tmp_path).load("nope")


def test_checkpoint_tampering_is_detected(tmp_path):
    store = CheckpointStore(tmp_path)
    store.save("run-1", {"step": 1})
    path = tmp_path / "run-1.json"
    record = json.loads(path.read_text())
    record["payload"]["state"]["step"] = 999  # edit without fixing checksum
    path.write_text(json.dumps(record))
    with pytest.raises(CheckpointError, match="integrity"):
        store.load("run-1")


def test_checkpoint_rejects_path_traversal(tmp_path):
    store = CheckpointStore(tmp_path)
    with pytest.raises(CheckpointError):
        store.save("../escape", {})
    with pytest.raises(CheckpointError):
        store.load("a/b")


def test_checkpoint_rejects_non_serialisable_state(tmp_path):
    with pytest.raises(CheckpointError):
        CheckpointStore(tmp_path).save("run-1", {"bad": object()})


def test_checkpoint_prune_keeps_newest(tmp_path):
    store = CheckpointStore(tmp_path)
    for i in range(5):
        store.save(f"run-{i}", {"i": i})
    assert store.prune(keep=2) == 3
    assert store.list_runs() == ["run-3", "run-4"]
    assert store.prune(keep=10) == 0


def test_checkpoint_delete(tmp_path):
    store = CheckpointStore(tmp_path)
    store.save("run-1", {})
    assert store.exists("run-1")
    assert store.delete("run-1") is True
    assert store.delete("run-1") is False


# -- token bucket ------------------------------------------------------

def test_token_bucket_allows_burst_then_blocks():
    clock = FakeClock()
    bucket = TokenBucket(capacity=3, refill_per_second=1.0, clock=clock)
    assert [bucket.try_acquire().allowed for _ in range(3)] == [True] * 3
    decision = bucket.try_acquire()
    assert not decision.allowed
    assert decision.retry_after_seconds == pytest.approx(1.0)


def test_token_bucket_refills_over_time():
    clock = FakeClock()
    bucket = TokenBucket(capacity=2, refill_per_second=2.0, clock=clock)
    bucket.try_acquire()
    bucket.try_acquire()
    assert not bucket.try_acquire().allowed
    clock.advance(0.5)  # one token back
    assert bucket.try_acquire().allowed


def test_token_bucket_never_exceeds_capacity():
    clock = FakeClock()
    bucket = TokenBucket(capacity=2, refill_per_second=100.0, clock=clock)
    clock.advance(60)
    assert bucket.available == 2.0


def test_token_bucket_validates_arguments():
    with pytest.raises(ValueError):
        TokenBucket(capacity=0, refill_per_second=1.0)
    with pytest.raises(ValueError):
        TokenBucket(capacity=1, refill_per_second=0)


# -- sliding window ----------------------------------------------------

def test_sliding_window_limits_per_key():
    clock = FakeClock()
    limiter = SlidingWindowLimiter(limit=2, window_seconds=60, clock=clock)
    assert limiter.try_acquire("tool-a").allowed
    assert limiter.try_acquire("tool-a").allowed
    blocked = limiter.try_acquire("tool-a")
    assert not blocked.allowed
    assert blocked.retry_after_seconds == pytest.approx(60.0)
    # A different key has its own quota.
    assert limiter.try_acquire("tool-b").allowed


def test_sliding_window_recovers_after_window():
    clock = FakeClock()
    limiter = SlidingWindowLimiter(limit=1, window_seconds=10, clock=clock)
    assert limiter.try_acquire().allowed
    clock.advance(10.1)
    assert limiter.try_acquire().allowed


def test_sliding_window_reset():
    limiter = SlidingWindowLimiter(limit=1, window_seconds=60,
                                   clock=FakeClock())
    assert limiter.try_acquire("k").allowed
    limiter.reset("k")
    assert limiter.try_acquire("k").allowed
