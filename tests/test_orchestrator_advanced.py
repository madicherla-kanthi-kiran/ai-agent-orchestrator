import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

from orchestrator.core import Executor, Orchestrator
from orchestrator.providers import Provider, ProviderRouter, RateLimited


def test_execution_budget_stops_runaway_plan():
    orch = Orchestrator(max_steps=2)
    results = orch.run_goal("step one then step two then step three then step four")
    assert [r.status for r in results] == ["ok", "ok", "budget-exceeded"]
    assert orch.summary()["by_status"]["budget-exceeded"] == 1


def test_retry_recovers_from_transient_tool_failure():
    calls = {"n": 0}

    def flaky_tool():
        calls["n"] += 1
        if calls["n"] < 2:
            raise RuntimeError("temporary network blip")
        return "recovered"

    orch = Orchestrator(executor=Executor({"fetch": flaky_tool}), max_retries=2)
    results = orch.run_goal("fetch telemetry")
    assert results[0].status == "ok"
    assert results[0].detail == "recovered"
    assert results[0].attempts == 2
    assert results[0].duration_ms >= 0.0


def test_retry_exhaustion_fails_and_stops_plan():
    def broken():
        raise ValueError("hard error")

    orch = Orchestrator(executor=Executor({"fetch": broken}), max_retries=1)
    results = orch.run_goal("fetch data then open notes")
    assert len(results) == 1
    assert results[0].status == "failed"
    assert results[0].attempts == 2


def test_provider_cooldown_recovers_after_clock_advances():
    now = [100.0]
    calls = {"a": 0}

    def handler_a(_prompt):
        calls["a"] += 1
        if calls["a"] == 1:
            raise RateLimited()
        return "from-a"

    router = ProviderRouter(
        [Provider("a", handler_a), Provider("b", lambda _p: "from-b")],
        clock=lambda: now[0],
    )
    first = router.complete("q1")
    assert first == ("b", "from-b")
    # Still within cooldown -> skips a
    second = router.complete("q2")
    assert second == ("b", "from-b")
    # Advance clock past 2^1 = 2s cooldown -> retries a
    now[0] += 5.0
    third = router.complete("q3")
    assert third == ("a", "from-a")
