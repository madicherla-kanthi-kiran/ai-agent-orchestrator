"""Zero-cost demo: fallback, cache and offline mode. No API key needed.

Run: python examples/free_tier_demo.py
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

from orchestrator import FreeFirstRouter
from orchestrator.providers import Provider, RateLimited


def exhausted(prompt):
    raise RateLimited("free quota used up")


def local_echo(prompt):
    return f"local handler answered: {prompt}"


def main():
    router = FreeFirstRouter(providers=[
        Provider("free-a", exhausted),
        Provider("local", local_echo),
    ])
    print(router.complete("summarise the meeting notes"))   # falls back
    print(router.complete("Summarise the meeting notes"))   # cache hit
    print("cache:", router.cache.stats())

    offline = FreeFirstRouter(providers=[], offline=True)
    print(offline.complete("draft a status update"))


if __name__ == "__main__":
    main()
