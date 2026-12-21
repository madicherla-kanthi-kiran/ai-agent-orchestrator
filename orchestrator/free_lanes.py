"""Groq / Cloudflare Workers AI free lanes with a 429 hard stop.

Additive layer on top of :mod:`orchestrator.free_tier`:

* Declarative lane descriptors for two legal free tiers (Groq and
  Cloudflare Workers AI). A lane is usable only when *all* of its
  environment variables are present; values are read only inside the
  handler at call time to build the auth header, and are never logged,
  returned, or stored. One account/key per provider -- no rotation.
* ``make_handler`` builds a ``Provider``-compatible callable. The
  transport is injectable, so tests run fully offline with mocks; the
  default transport is stdlib ``urllib`` and is only used when a caller
  explicitly routes a prompt through a configured lane.
* ``LaneRouter`` is cache-first (reusing ``ResponseCache``) and treats
  HTTP 429 as a **hard stop for that provider for the whole run**: the
  provider is blocked, never retried (not even at a lower rate), and
  fallback goes only to a *different* provider. When every lane is
  blocked/down it returns the labelled offline response, or raises
  ``ProviderError`` if offline fallback is disabled.

Model names are configurable defaults (``GROQ_MODEL`` /
``CLOUDFLARE_AI_MODEL`` env overrides), not a claim that a given model
is on a free tier today -- free catalogues change, so verify the model
in the provider console before relying on it.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional

from .free_tier import ResponseCache, offline_response
from .providers import Provider, ProviderError, RateLimited

# Transport contract: (url, headers, payload_dict) -> (status, body_dict).
# Tests inject a mock; production uses _urllib_transport.
Transport = Callable[[str, dict, dict], "tuple[int, dict]"]


@dataclass(frozen=True)
class FreeLane:
    """One free-tier provider lane. ``env_vars`` must ALL be present."""

    name: str
    env_vars: tuple
    default_model: str
    model_env_var: str
    tasks: frozenset = frozenset({"chat", "code", "reasoning", "summarize"})

    def available(self, env: Optional[Mapping[str, str]] = None) -> bool:
        environ = os.environ if env is None else env
        return all(environ.get(name) for name in self.env_vars)

    def missing_env_vars(self, env: Optional[Mapping[str, str]] = None) -> list:
        environ = os.environ if env is None else env
        return [name for name in self.env_vars if not environ.get(name)]

    def model(self, env: Optional[Mapping[str, str]] = None) -> str:
        environ = os.environ if env is None else env
        return environ.get(self.model_env_var) or self.default_model

    def url(self, env: Optional[Mapping[str, str]] = None) -> str:
        environ = os.environ if env is None else env
        if self.name == "groq":
            return "https://api.groq.com/openai/v1/chat/completions"
        if self.name == "cloudflare":
            account = environ.get("CLOUDFLARE_ACCOUNT_ID", "")
            if not account:
                raise ProviderError(
                    "cloudflare lane needs CLOUDFLARE_ACCOUNT_ID")
            return ("https://api.cloudflare.com/client/v4/accounts/"
                    f"{account}/ai/run/{self.model(environ)}")
        raise ProviderError(f"unknown lane: {self.name}")

    def payload(self, prompt: str,
                env: Optional[Mapping[str, str]] = None) -> dict:
        if self.name == "cloudflare":
            return {"messages": [{"role": "user", "content": prompt}]}
        return {"model": self.model(env),
                "messages": [{"role": "user", "content": prompt}]}

    def parse(self, body: dict) -> str:
        try:
            if self.name == "cloudflare":
                return body["result"]["response"]
            return body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(
                f"{self.name}: unexpected response shape") from exc


GROQ_LANE = FreeLane(
    name="groq",
    env_vars=("GROQ_API_KEY",),
    default_model="llama-3.1-8b-instant",
    model_env_var="GROQ_MODEL",
)
CLOUDFLARE_LANE = FreeLane(
    name="cloudflare",
    env_vars=("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"),
    default_model="@cf/meta/llama-3.1-8b-instruct",
    model_env_var="CLOUDFLARE_AI_MODEL",
)
FREE_LANES = (GROQ_LANE, CLOUDFLARE_LANE)


def available_lanes(env: Optional[Mapping[str, str]] = None) -> list:
    """Lanes whose env vars are all present (names only, no values)."""
    return [lane for lane in FREE_LANES if lane.available(env)]


def _urllib_transport(url: str, headers: dict, payload: dict):
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}


def make_handler(lane: FreeLane, transport: Optional[Transport] = None,
                 env: Optional[Mapping[str, str]] = None):
    """Return a ``callable(prompt) -> str`` for ``lane``.

    Raises ``RateLimited`` on HTTP 429 (so ``LaneRouter`` hard-stops
    the lane) and ``ProviderError`` on any other non-2xx. The API key
    is read from ``env``/``os.environ`` at call time and only placed
    in the Authorization header handed to the transport.
    """
    send = transport or _urllib_transport

    def handler(prompt: str) -> str:
        environ = os.environ if env is None else env
        missing = lane.missing_env_vars(environ)
        if missing:
            raise ProviderError(
                f"{lane.name}: missing env vars {', '.join(missing)}")
        key_var = ("GROQ_API_KEY" if lane.name == "groq"
                   else "CLOUDFLARE_API_TOKEN")
        headers = {"Content-Type": "application/json",
                   "Authorization": f"Bearer {environ[key_var]}"}
        status, body = send(lane.url(environ), headers,
                            lane.payload(prompt, environ))
        if status == 429:
            raise RateLimited(f"{lane.name}: HTTP 429")
        if not 200 <= status < 300:
            raise ProviderError(f"{lane.name}: HTTP {status}")
        return lane.parse(body)

    return handler


def lane_provider(lane: FreeLane, transport: Optional[Transport] = None,
                  env: Optional[Mapping[str, str]] = None) -> Provider:
    return Provider(name=lane.name, handler=make_handler(lane, transport, env))


@dataclass
class LaneRouter:
    """Cache-first router over free lanes with a per-run 429 hard stop.

    ``providers`` is an ordered list of ``Provider`` objects (build
    them with :func:`lane_provider`, or pass any handler). A provider
    that raises ``RateLimited`` is added to ``blocked`` and is never
    called again by this router instance; fallback only ever goes to
    a different provider. Repeat prompts are served from cache with
    zero provider calls.
    """

    providers: list = field(default_factory=list)
    cache: ResponseCache = field(default_factory=ResponseCache)
    allow_offline_fallback: bool = True
    blocked: set = field(default_factory=set)
    stats: dict = field(default_factory=lambda: {
        "cache_hits": 0, "fallbacks": 0, "rate_limited": []})

    def complete(self, prompt: str) -> tuple:
        if not prompt or not prompt.strip():
            raise ValueError("prompt must not be empty")
        cached = self.cache.get(prompt)
        if cached is not None:
            self.stats["cache_hits"] += 1
            provider, response = cached
            return f"cache:{provider}", response
        errors = []
        for index, provider in enumerate(self.providers):
            if provider.name in self.blocked:
                errors.append(f"{provider.name}:429-hard-stop")
                continue
            try:
                text = provider.handler(prompt)
            except RateLimited:
                # HARD STOP: never retry this provider in this run.
                self.blocked.add(provider.name)
                self.stats["rate_limited"].append(provider.name)
                errors.append(f"{provider.name}:429-hard-stop")
                continue
            except Exception as exc:  # fall through to a different lane
                errors.append(f"{provider.name}:{type(exc).__name__}")
                continue
            if index > 0 or errors:
                self.stats["fallbacks"] += 1
            self.cache.put(prompt, provider.name, text)
            return provider.name, text
        if self.allow_offline_fallback:
            return "offline", offline_response(prompt)
        raise ProviderError("all free lanes unavailable: " + "; ".join(errors))

    @classmethod
    def from_env(cls, transport: Optional[Transport] = None,
                 env: Optional[Mapping[str, str]] = None, **kwargs):
        """Router over only the lanes whose env vars are present.

        With no keys set this is an empty, offline-only router -- a
        valid zero-cost configuration. No network call is made here.
        """
        environ = os.environ if env is None else env
        providers = [lane_provider(lane, transport, environ)
                     for lane in available_lanes(environ)]
        return cls(providers=providers, **kwargs)
