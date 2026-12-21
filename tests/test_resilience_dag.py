import pathlib
import sys
import threading
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

from orchestrator.dag import (
    CycleError,
    Dag,
    DagScheduler,
    DuplicateTaskError,
    TaskStatus,
    UnknownDependencyError,
)
from orchestrator.resilience import (
    BudgetExceeded,
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
    OperationTimeoutError,
    RetryPolicy,
    TokenCostBudget,
    retry,
    retryable,
    timeout,
    with_timeout,
)


# ---------------------------------------------------------------------------
# Retry: exponential backoff + deterministic jitter
# ---------------------------------------------------------------------------

def test_retry_succeeds_after_transient_failures():
    calls, slept, seen = [], [], []
    policy = RetryPolicy(max_attempts=4, base_delay=0.1, jitter_fraction=0)

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("down")
        return "ok"

    result = retry(flaky, policy, sleep=slept.append,
                   on_retry=lambda a, e, d: seen.append((a, str(e), d)))
    assert result == "ok"
    assert len(calls) == 3
    assert slept == [0.1, 0.2]  # pure exponential, no jitter
    assert seen == [(0, "down", 0.1), (1, "down", 0.2)]


def test_retry_reraises_last_exception_when_exhausted():
    calls = []

    def always_fails():
        calls.append(1)
        raise ValueError(f"failure {len(calls)}")

    with pytest.raises(ValueError, match="failure 3"):
        retry(always_fails, RetryPolicy(max_attempts=3, base_delay=0),
              sleep=lambda s: None)
    assert len(calls) == 3


def test_retry_does_not_retry_unlisted_exceptions():
    calls = []

    def bad_input():
        calls.append(1)
        raise ValueError("not transient")

    with pytest.raises(ValueError):
        retry(bad_input, RetryPolicy(max_attempts=5, base_delay=0),
              retry_on=(ConnectionError,), sleep=lambda s: None)
    assert len(calls) == 1


def test_backoff_is_capped_at_max_delay():
    policy = RetryPolicy(max_attempts=6, base_delay=1.0, max_delay=3.0,
                         multiplier=2.0, jitter_fraction=0)
    assert policy.delays() == [1.0, 2.0, 3.0, 3.0, 3.0]


def test_jitter_is_deterministic_per_seed_and_bounded():
    a = RetryPolicy(max_attempts=8, base_delay=0.5, max_delay=10.0,
                    jitter_fraction=0.25, seed=42)
    b = RetryPolicy(max_attempts=8, base_delay=0.5, max_delay=10.0,
                    jitter_fraction=0.25, seed=42)
    other = RetryPolicy(max_attempts=8, base_delay=0.5, max_delay=10.0,
                        jitter_fraction=0.25, seed=43)
    assert a.delays() == b.delays()          # same seed, same sequence
    assert a.delays() != other.delays()      # seed actually matters
    assert a.delay_for(3) == a.delays()[3]   # pure: order-independent
    for attempt, delay in enumerate(a.delays()):
        capped = min(10.0, 0.5 * 2 ** attempt)
        assert capped * 0.75 <= delay <= capped * 1.25


def test_retryable_decorator_and_policy_validation():
    attempts = []

    @retryable(RetryPolicy(max_attempts=2, base_delay=0))
    def flaky(x):
        attempts.append(x)
        if len(attempts) == 1:
            raise ConnectionError("down")
        return x * 2

    assert flaky(21) == 42
    with pytest.raises(ValueError):
        RetryPolicy(max_attempts=0)
    with pytest.raises(ValueError):
        RetryPolicy(base_delay=2.0, max_delay=1.0)
    with pytest.raises(ValueError):
        RetryPolicy(jitter_fraction=1.5)


# ---------------------------------------------------------------------------
# Circuit breaker
# ---------------------------------------------------------------------------

class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_circuit_opens_after_threshold_and_fails_fast():
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=30,
                             clock=clock)
    calls = []

    def failing():
        calls.append(1)
        raise ConnectionError("down")

    for _ in range(3):
        with pytest.raises(ConnectionError):
            breaker.call(failing)
    assert breaker.state is CircuitState.OPEN
    assert breaker.consecutive_failures == 3

    clock.now = 10.0
    with pytest.raises(CircuitOpenError) as excinfo:
        breaker.call(failing)
    assert excinfo.value.retry_after == pytest.approx(20.0)
    assert len(calls) == 3  # fail-fast: the function never ran


def test_circuit_half_open_probe_recovers_and_reopens():
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=10,
                             success_threshold=2, clock=clock)

    def failing():
        raise ConnectionError("down")

    with pytest.raises(ConnectionError):
        breaker.call(failing)
    assert breaker.state is CircuitState.OPEN

    clock.now = 10.0
    assert breaker.state is CircuitState.HALF_OPEN
    # A failed probe re-opens for another full timeout.
    with pytest.raises(ConnectionError):
        breaker.call(failing)
    assert breaker.state is CircuitState.OPEN

    clock.now = 20.0
    assert breaker.call(lambda: "probe 1") == "probe 1"
    assert breaker.state is CircuitState.HALF_OPEN  # needs 2 successes
    assert breaker.call(lambda: "probe 2") == "probe 2"
    assert breaker.state is CircuitState.CLOSED
    assert breaker.consecutive_failures == 0


def test_circuit_success_resets_failure_count_and_ignores_other_errors():
    breaker = CircuitBreaker(failure_threshold=2, recovery_timeout=10,
                             expected_exceptions=(ConnectionError,),
                             clock=FakeClock())

    def failing():
        raise ConnectionError("down")

    with pytest.raises(ConnectionError):
        breaker.call(failing)
    assert breaker.call(lambda: "ok") == "ok"
    assert breaker.consecutive_failures == 0
    # Unlisted exceptions propagate without counting toward the breaker.
    with pytest.raises(ValueError):
        breaker.call(lambda: (_ for _ in ()).throw(ValueError("bug")))
    assert breaker.state is CircuitState.CLOSED
    assert breaker.consecutive_failures == 0
    breaker.reset()
    assert breaker.state is CircuitState.CLOSED


def test_circuit_half_open_allows_only_one_probe_at_a_time():
    clock = FakeClock()
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=5,
                             clock=clock)
    with pytest.raises(ConnectionError):
        breaker.call(lambda: (_ for _ in ()).throw(ConnectionError()))
    clock.now = 5.0

    probe_started, release_probe = threading.Event(), threading.Event()
    outcome = {}

    def probe():
        probe_started.set()
        release_probe.wait(5)
        return "recovered"

    thread = threading.Thread(
        target=lambda: outcome.setdefault("value", breaker.call(probe)))
    thread.start()
    assert probe_started.wait(5)
    with pytest.raises(CircuitOpenError):
        breaker.call(lambda: "second probe must not run")
    release_probe.set()
    thread.join(5)
    assert outcome["value"] == "recovered"
    assert breaker.state is CircuitState.CLOSED


# ---------------------------------------------------------------------------
# Token / cost budget
# ---------------------------------------------------------------------------

def test_budget_charges_tokens_and_computed_cost():
    budget = TokenCostBudget(max_tokens=10_000, max_cost=1.0,
                             input_cost_per_1k=0.10, output_cost_per_1k=0.30)
    record = budget.charge(input_tokens=1000, output_tokens=500,
                           label="summarise")
    assert record.total_tokens == 1500
    assert record.cost == pytest.approx(0.10 + 0.15)
    assert budget.used_tokens == 1500
    assert budget.remaining_tokens == 8500
    assert budget.remaining_cost == pytest.approx(0.75)
    assert budget.estimate_cost(2000, 0) == pytest.approx(0.20)
    assert budget.snapshot()["charges"] == 1
    assert budget.history[0].label == "summarise"


def test_budget_exceeded_is_atomic_for_tokens_and_cost():
    budget = TokenCostBudget(max_tokens=100, max_cost=0.50)
    budget.charge(input_tokens=60, cost=0.40)
    with pytest.raises(BudgetExceeded) as excinfo:
        budget.charge(input_tokens=41, cost=0.0)  # tokens would overflow
    assert excinfo.value.limit == 100
    assert excinfo.value.used == 60
    with pytest.raises(BudgetExceeded):
        budget.charge(input_tokens=1, cost=0.11)  # cost would overflow
    # Neither failed charge was applied.
    assert budget.used_tokens == 60
    assert budget.used_cost == pytest.approx(0.40)
    assert not budget.can_afford(input_tokens=41)
    assert budget.can_afford(input_tokens=40, cost=0.10)
    budget.charge(input_tokens=40, cost=0.10)  # exactly at both limits: ok
    assert budget.remaining_tokens == 0


def test_budget_unbounded_tracking_and_validation():
    budget = TokenCostBudget()
    budget.charge(input_tokens=10 ** 9, cost=123.45)
    assert budget.remaining_tokens is None
    assert budget.remaining_cost is None
    budget.reset()
    assert budget.used_tokens == 0 and budget.history == ()
    with pytest.raises(ValueError):
        budget.charge(input_tokens=-1)
    with pytest.raises(ValueError):
        budget.charge(cost=-0.01)
    with pytest.raises(ValueError):
        TokenCostBudget(max_tokens=-5)


def test_budget_is_thread_safe_under_concurrent_charges():
    budget = TokenCostBudget(max_tokens=1000)

    def charge_ten():
        for _ in range(10):
            try:
                budget.charge(input_tokens=10)
            except BudgetExceeded:
                pass

    threads = [threading.Thread(target=charge_ten) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # 20 threads x 100 tokens wanted, 1000 available: never overshoots.
    assert budget.used_tokens == 1000
    assert len(budget.history) == 100


# ---------------------------------------------------------------------------
# Timeout wrapper
# ---------------------------------------------------------------------------

def test_with_timeout_returns_result_and_propagates_errors():
    assert with_timeout(lambda a, b=0: a + b, 1.0, 20, b=22) == 42
    with pytest.raises(ValueError, match="boom"):
        with_timeout(lambda: (_ for _ in ()).throw(ValueError("boom")), 1.0)


def test_with_timeout_unblocks_caller_promptly():
    start = time.monotonic()
    with pytest.raises(OperationTimeoutError) as excinfo:
        with_timeout(time.sleep, 0.05, 0.6)
    assert time.monotonic() - start < 0.4
    assert excinfo.value.timeout == 0.05
    assert isinstance(excinfo.value, TimeoutError)


def test_timeout_decorator_and_validation():
    @timeout(1.0)
    def quick():
        return "done"

    assert quick() == "done"
    with pytest.raises(ValueError):
        with_timeout(lambda: None, 0)
    with pytest.raises(ValueError):
        timeout(-1)


# ---------------------------------------------------------------------------
# DAG: structure, cycle detection, critical path
# ---------------------------------------------------------------------------

def diamond():
    dag = Dag()
    dag.add_task("a", lambda: 1, duration=1.0)
    dag.add_task("b", lambda deps: deps["a"] + 1,
                 dependencies=("a",), duration=3.0)
    dag.add_task("c", lambda deps: deps["a"] + 2,
                 dependencies=("a",), duration=1.0)
    dag.add_task("d", lambda deps: deps["b"] * deps["c"],
                 dependencies=("b", "c"), duration=2.0)
    return dag


def test_dag_topological_order_levels_and_critical_path():
    dag = diamond()
    order = dag.topological_order()
    assert order[0] == "a" and order[-1] == "d"
    assert set(order[1:3]) == {"b", "c"}
    assert dag.levels() == [["a"], ["b", "c"], ["d"]]
    path, total = dag.critical_path()
    assert path == ["a", "b", "d"]       # 1 + 3 + 2 beats 1 + 1 + 2
    assert total == pytest.approx(6.0)
    assert Dag().critical_path().path == ()


def test_dag_rejects_duplicates_unknown_deps_and_self_loop():
    dag = Dag()
    dag.add_task("a", lambda: 1)
    with pytest.raises(DuplicateTaskError):
        dag.add_task("a", lambda: 2)
    with pytest.raises(CycleError):
        dag.add_task("self", lambda: 1, dependencies=("self",))

    dangling = Dag()
    dangling.add_task("a", lambda: 1, dependencies=("ghost",))
    with pytest.raises(UnknownDependencyError) as excinfo:
        dangling.validate()
    assert excinfo.value.dependency == "ghost"


def test_dag_cycle_detection_reports_the_cycle_and_runs_nothing():
    ran = []
    dag = Dag()
    dag.add_task("a", lambda: ran.append("a"), dependencies=("c",))
    dag.add_task("b", lambda: ran.append("b"), dependencies=("a",))
    dag.add_task("c", lambda: ran.append("c"), dependencies=("b",))
    with pytest.raises(CycleError) as excinfo:
        dag.run()
    assert set(excinfo.value.cycle) == {"a", "b", "c"}
    assert excinfo.value.cycle[0] == excinfo.value.cycle[-1]
    assert ran == []  # validation happens before any task executes


# ---------------------------------------------------------------------------
# DAG: parallel execution and failure handling
# ---------------------------------------------------------------------------

def test_dag_run_passes_dependency_results():
    result = diamond().run(max_workers=2)
    assert result.success
    assert result.results == {"a": 1, "b": 2, "c": 3, "d": 6}
    assert result.completion_order[0] == "a"
    assert result.completion_order[-1] == "d"
    assert all(s is TaskStatus.SUCCEEDED for s in result.statuses.values())
    assert set(result.durations) == {"a", "b", "c", "d"}


def test_dag_runs_independent_tasks_in_parallel():
    # Both tasks must be inside the barrier at once; serial execution
    # would trip the barrier timeout and fail the tasks.
    barrier = threading.Barrier(2)

    def rendezvous(name):
        barrier.wait(5)  # raises if the other task is not running too
        return name

    dag = Dag()
    dag.add_task("left", lambda: rendezvous("left"))
    dag.add_task("right", lambda: rendezvous("right"))
    dag.add_task("join", lambda deps: sorted(deps.values()),
                 dependencies=("left", "right"))
    result = DagScheduler(max_workers=2).run(dag)
    assert result.success
    assert result.results["join"] == ["left", "right"]


def test_dag_failure_skips_dependents_but_not_independent_branches():
    dag = Dag()
    dag.add_task("bad", lambda: (_ for _ in ()).throw(RuntimeError("nope")))
    dag.add_task("child", lambda deps: "never", dependencies=("bad",))
    dag.add_task("grandchild", lambda deps: "never",
                 dependencies=("child",))
    dag.add_task("independent", lambda: "fine")
    result = dag.run(max_workers=2)
    assert not result.success
    assert result.statuses["bad"] is TaskStatus.FAILED
    assert result.statuses["child"] is TaskStatus.SKIPPED
    assert result.statuses["grandchild"] is TaskStatus.SKIPPED
    assert result.statuses["independent"] is TaskStatus.SUCCEEDED
    assert result.results == {"independent": "fine"}
    assert isinstance(result.errors["bad"], RuntimeError)
    with pytest.raises(RuntimeError, match="nope"):
        result.raise_if_failed()


def test_dag_fail_fast_stops_scheduling_new_tasks():
    dag = Dag()
    dag.add_task("bad", lambda: (_ for _ in ()).throw(RuntimeError("nope")))
    dag.add_task("later", lambda: "must not start")
    # One worker: 'bad' (inserted first) runs and fails before 'later'
    # can be submitted.
    result = dag.run(max_workers=1, fail_fast=True)
    assert result.statuses["bad"] is TaskStatus.FAILED
    assert result.statuses["later"] is TaskStatus.SKIPPED

    relaxed = dag.run(max_workers=1, fail_fast=False)
    assert relaxed.statuses["later"] is TaskStatus.SUCCEEDED


def test_dag_empty_and_worker_validation():
    result = Dag().run()
    assert result.success and result.results == {}
    with pytest.raises(ValueError):
        DagScheduler(max_workers=0)
