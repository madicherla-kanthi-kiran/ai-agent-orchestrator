import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))
import pytest
from orchestrator.free_tier import (
    FreeFirstRouter, ResponseCache, available_free_providers,
    normalise_prompt, offline_requested, offline_response, prompt_key,
)
from orchestrator.providers import Provider, ProviderError, RateLimited


def test_normalise_and_key():
    assert normalise_prompt("  Hello   WORLD ") == "hello world"
    assert prompt_key("Hello world") == prompt_key(" hello  WORLD")
    assert prompt_key("a") != prompt_key("b")


def test_cache_hit_ttl_and_eviction():
    now = [0.0]
    cache = ResponseCache(maxsize=2, ttl_seconds=10, clock=lambda: now[0])
    cache.put("one", "p1", "r1")
    assert cache.get(" ONE ") == ("p1", "r1")
    now[0] = 11.0
    assert cache.get("one") is None  # expired
    cache.put("a", "p", "1"); cache.put("b", "p", "2"); cache.put("c", "p", "3")
    assert cache.get("a") is None  # evicted (LRU, maxsize=2)
    assert cache.stats()["size"] == 2
    with pytest.raises(ValueError):
        ResponseCache(maxsize=0)


def test_router_cache_avoids_second_provider_call():
    calls = []
    router = FreeFirstRouter(providers=[
        Provider("free-a", lambda p: calls.append(p) or "answer")])
    assert router.complete("What is 2+2?") == ("free-a", "answer")
    assert router.complete("what is 2+2?") == ("cache:free-a", "answer")
    assert len(calls) == 1


def test_router_falls_back_then_offline():
    def limited(prompt):
        raise RateLimited("quota")
    router = FreeFirstRouter(providers=[
        Provider("free-a", limited),
        Provider("free-b", lambda p: "second answer")])
    assert router.complete("hi") == ("free-b", "second answer")

    dead = FreeFirstRouter(providers=[Provider("free-a", limited)])
    source, text = dead.complete("plan my day")
    assert source == "offline" and "offline mode" in text
    assert "plan my day" in text

    strict = FreeFirstRouter(providers=[Provider("free-a", limited)],
                             allow_offline_fallback=False)
    with pytest.raises(ProviderError):
        strict.complete("hi")


def test_offline_mode_and_empty_prompt():
    router = FreeFirstRouter(providers=[], offline=True)
    source, text = router.complete("write a summary")
    assert source == "offline"
    assert offline_response("") .startswith("[offline mode]")
    with pytest.raises(ValueError):
        router.complete("   ")


def test_env_presence_only_and_from_env():
    env = {"GEMINI_API_KEY": "x", "ORCHESTRATOR_OFFLINE": "1"}
    assert available_free_providers(env) == ["GEMINI_API_KEY"]
    assert offline_requested(env) is True
    assert offline_requested({}) is False
    router = FreeFirstRouter.from_env(
        {"GEMINI_API_KEY": lambda p: "g", "GROQ_API_KEY": lambda p: "q"},
        env={"GEMINI_API_KEY": "x"})
    assert [p.name for p in router.providers] == ["GEMINI_API_KEY"]
    assert router.offline is False
    # No keys at all is a valid zero-cost configuration.
    empty = FreeFirstRouter.from_env(
        {"GEMINI_API_KEY": lambda p: "g"}, env={})
    assert empty.providers == []
    assert empty.complete("hello")[0] == "offline"
