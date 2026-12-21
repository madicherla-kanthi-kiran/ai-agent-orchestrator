"""Optional adapters for LangGraph, CrewAI and MCP.

None of these are dependencies: the core runs on the standard library
alone. Each adapter checks for its library at call time and raises a
clear ``ImportError`` if it is missing, instead of failing at import
time or pretending to work. The MCP schema conversion is pure data
transformation, so it works (and is tested) without the MCP package.
"""
import importlib.util


def available_adapters():
    """Which optional libraries are installed in this environment."""
    return {
        "langgraph": importlib.util.find_spec("langgraph") is not None,
        "crewai": importlib.util.find_spec("crewai") is not None,
        "mcp": importlib.util.find_spec("mcp") is not None,
    }


def to_mcp_tools(registry):
    """Registry tools as MCP-style tool definitions (name/description/
    inputSchema), ready to serve from an MCP server."""
    return [
        {
            "name": schema["name"],
            "description": schema["description"],
            "inputSchema": schema["parameters"],
        }
        for schema in registry.schemas()
    ]


def langgraph_node(runtime):
    """Wrap a runtime as a LangGraph node: state dict in, update out.

    The node reads ``state["goal"]`` and returns ``{"results": [...]}``
    with one ``{action, status, detail}`` dict per step, so it can sit
    in a StateGraph next to model nodes while this package keeps
    handling planning, guardrails, approval and audit.
    """
    if importlib.util.find_spec("langgraph") is None:
        raise ImportError(
            "langgraph is not installed; install it to use this adapter "
            "(the core orchestrator does not need it)"
        )

    def node(state):
        report = runtime.run_goal(state["goal"])
        return {
            "results": [
                {"action": r.step.action, "status": r.status, "detail": r.detail}
                for r in report.results
            ]
        }

    return node


def crewai_tool(tool):
    """Wrap one registry ``Tool`` as a CrewAI tool object."""
    if importlib.util.find_spec("crewai") is None:
        raise ImportError(
            "crewai is not installed; install it to use this adapter "
            "(the core orchestrator does not need it)"
        )
    from crewai.tools import tool as crewai_tool_decorator

    @crewai_tool_decorator(tool.name)
    def _wrapped(**kwargs):
        return str(tool.handler(**kwargs))

    _wrapped.description = tool.description
    return _wrapped
