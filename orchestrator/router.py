"""Router: assign each step to an agent and, when possible, a tool.

Routing is deterministic keyword scoring over the step text, plus a
verb-to-tool map for steps the planner did not already structure. The
decision includes the score and a human-readable reason so the audit
log can explain *why* a step went where it went. Swap in a
model-based router behind the same ``route(step)`` interface if needed.
"""
import re
from dataclasses import dataclass

# Verb in the action -> tool name, for steps without a planner tool.
_VERB_TOOLS = {
    "calculate": "calculator",
    "compute": "calculator",
    "echo": "echo",
    "count": "word_count",
    "summarise": "summarise",
    "summarize": "summarise",
    "slugify": "slugify",
    "send": "send_message",
    "message": "send_message",
    "email": "send_message",
}


@dataclass
class Agent:
    name: str
    description: str
    keywords: tuple = ()
    tools: tuple = ()


@dataclass
class RouteDecision:
    agent: str
    tool: str | None
    score: int
    reason: str


def default_agents():
    return [
        Agent(
            "analyst", "Numbers and text measurement.",
            keywords=("calculate", "compute", "count", "analyse", "analyze",
                      "measure", "total", "average"),
            tools=("calculator", "word_count"),
        ),
        Agent(
            "writer", "Drafting, summarising and formatting text.",
            keywords=("summarise", "summarize", "write", "draft", "slugify",
                      "rewrite", "notes"),
            tools=("summarise", "slugify", "echo"),
        ),
        Agent(
            "communicator", "Messages to people (approval-gated).",
            keywords=("send", "message", "email", "notify", "publish"),
            tools=("send_message",),
        ),
        Agent(
            "operator", "Housekeeping actions (approval-gated when risky).",
            keywords=("delete", "remove", "archive", "clean", "deploy"),
            tools=("delete_note",),
        ),
        Agent("generalist", "Fallback for anything unmatched."),
    ]


class Router:
    def __init__(self, agents=None):
        self.agents = list(agents) if agents is not None else default_agents()

    def route(self, step):
        text = step.action.lower()
        words = set(re.findall(r"[a-z]+", text))

        tool = step.tool
        if tool is None and words:
            first = re.findall(r"[a-z]+", text)[0]
            tool = _VERB_TOOLS.get(first)

        # A known tool pins the agent that owns it.
        if tool:
            for agent in self.agents:
                if tool in agent.tools:
                    return RouteDecision(
                        agent.name, tool, 10,
                        f"tool '{tool}' belongs to agent '{agent.name}'",
                    )

        best, best_score, matched = None, 0, []
        for agent in self.agents:
            hits = [kw for kw in agent.keywords if kw in words]
            if len(hits) > best_score:
                best, best_score, matched = agent, len(hits), hits
        if best is not None:
            return RouteDecision(
                best.name, tool, best_score,
                f"keywords {matched} match agent '{best.name}'",
            )
        return RouteDecision(
            "generalist", tool, 0, "no keyword match; generalist fallback"
        )
