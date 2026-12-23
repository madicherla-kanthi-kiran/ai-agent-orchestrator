"""Runnable example: register a typed local tool and run it safely.

Run from the repository root:  python examples/custom_tool.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator import AgentRuntime, Tool


def main() -> None:
    runtime = AgentRuntime()
    runtime.registry.register(Tool(
        name="reverse_text",
        description="Reverse a short text value",
        handler=lambda text: text[::-1],
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string", "maxLength": 200}},
            "required": ["text"],
            "additionalProperties": False,
        },
        risk="safe",
    ))
    print("direct call:", runtime.registry.call("reverse_text", {"text": "safe agents"}))
    report = runtime.run_goal("count words in safe agent systems")
    print("goal statuses:", report.statuses)
    print("goal results:", [result.detail for result in report.results])


if __name__ == "__main__":
    main()
