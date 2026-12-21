"""Mock-only tests for Groq/Cloudflare free lanes (no live calls, no real keys)."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))
import pytest
from orchestrator.free_lanes import (
    CLOUDFLARE_LANE, GROQ_LANE, LaneRouter, available_lanes,
    lane_provider, make_handler,
)
from orchestrator.providers import Provider, ProviderError, RateLimited

FAKE_ENV = {"GROQ_API_KEY": "test-groq-key",
            "CLOUDFLARE_ACCOUNT_ID": "acct123",
            "CLOUDFLARE_API_TOKEN": "test-cf-token"}


def mock_transport(status=200, groq_text="groq answer", cf_text="cf answer",
                   calls=None):
    def send(url, headers, payload):
        if calls is not None:
            calls.append((url, headers, payload))
        if status != 200:
            return status, {}
        if "cloudflare" in url:
            return 200, {"result": {"response": cf_text}}
        return 200, {"choices": [{"message": {"content": groq_text}}]}
    return send


def test_lane_availability_needs_all_env_vars():
    assert available_lanes({}) == []
    assert [l.name for l in available_lanes(FAKE_ENV)] == ["groq", "cloudflare"]
    # Cloudflare needs BOTH account id and token.
    partial = {"CLOUDFLARE_API_TOKEN": "x"}
    assert CLOUDFLARE_LANE.available(partial) is False
    assert CLOUDFLARE_LANE.missing_env_vars(partial) == ["CLOUDFLARE_ACCOUNT_ID"]


def test_urls_models_and_payloads():
    assert GROQ_LANE.url(FAKE_ENV).endswith("/openai/v1/chat/completions")
    cf_url = CLOUDFLARE_LANE.url(FAKE_ENV)
    assert "/accounts/acct123/ai/run/@cf/meta/llama-3.1-8b-instruct" in cf_url
    # Model override via env, no code change.
    env = {**FAKE_ENV, "GROQ_MODEL": "custom-model"}
    assert GROQ_LANE.payload("hi", env)["model"] == "custom-model"
    with pytest.raises(ProviderError):
        CLOUDFLARE_LANE.url({})


def test_handler_parses_both_shapes_and_sends_bearer():
    calls = []
    groq = make_handler(GROQ_LANE, mock_transport(calls=calls), FAKE_ENV)
    assert groq("hello") == "groq answer"
    assert calls[0][1]["Authorization"] == "Bearer test-groq-key"
    cf = make_handler(CLOUDFLARE_LANE, mock_transport(), FAKE_ENV)
    assert cf("hello") == "cf answer"


def test_handler_429_and_5xx_and_missing_key():
    with pytest.raises(RateLimited):
        make_handler(GROQ_LANE, mock_transport(status=429), FAKE_ENV)("hi")
    with pytest.raises(ProviderError):
        make_handler(GROQ_LANE, mock_transport(status=503), FAKE_ENV)("hi")
    with pytest.raises(ProviderError):
        make_handler(GROQ_LANE, mock_transport(), {})("hi")
    bad_shape = lambda url, h, p: (200, {"nope": True})
    with pytest.raises(ProviderError):
        make_handler(GROQ_LANE, bad_shape, FAKE_ENV)("hi")


def test_router_cache_zero_extra_calls():
    calls = []
    router = LaneRouter(providers=[
        lane_provider(GROQ_LANE, mock_transport(calls=calls), FAKE_ENV)])
    assert router.complete("What is 2+2?") == ("groq", "groq answer")
    assert router.complete("what is 2+2?") == ("cache:groq", "groq answer")
    assert len(calls) == 1 and router.stats["cache_hits"] == 1


def test_429_hard_stop_never_retried_fallback_to_other_lane():
    groq_calls = []
    router = LaneRouter(providers=[
        lane_provider(GROQ_LANE,
                      mock_transport(status=429, calls=groq_calls), FAKE_ENV),
        lane_provider(CLOUDFLARE_LANE, mock_transport(), FAKE_ENV)])
    for i in range(3):
        source, _ = router.complete(f"unique question {i}")
        assert source == "cloudflare"
    assert len(groq_calls) == 1  # called exactly once across 3 requests
    assert "groq" in router.blocked
    assert router.stats["rate_limited"] == ["groq"]


def test_all_429_offline_or_raise_and_empty_prompt():
    router = LaneRouter(providers=[
        Provider("groq", lambda p: (_ for _ in ()).throw(RateLimited())),
        Provider("cloudflare", lambda p: (_ for _ in ()).throw(RateLimited()))])
    source, text = router.complete("plan my day")
    assert source == "offline" and "offline mode" in text
    strict = LaneRouter(providers=router.providers,
                        allow_offline_fallback=False)
    strict.blocked = set(router.blocked)
    with pytest.raises(ProviderError):
        strict.complete("another question")
    with pytest.raises(ValueError):
        router.complete("   ")


def test_from_env_offline_only_without_keys():
    empty = LaneRouter.from_env(env={})
    assert empty.providers == []
    assert empty.complete("hello")[0] == "offline"
    full = LaneRouter.from_env(transport=mock_transport(), env=FAKE_ENV)
    assert [p.name for p in full.providers] == ["groq", "cloudflare"]
    assert full.complete("hello") == ("groq", "groq answer")
