"""Tool registry with JSON-schema-style argument validation.

Tools declare their parameters up front (a small, predictable subset of
JSON Schema: ``type``, ``required``, ``enum``, ``additionalProperties``),
so a planner or model cannot call a tool with the wrong shape and get a
confusing crash deep inside the handler. Each tool also carries a risk
label and a budget cost, which the guardrails and approval gate use.
"""
import ast
import operator
import re
from dataclasses import dataclass, field


class ToolError(Exception):
    """Unknown tool, duplicate registration, or invalid arguments."""


@dataclass
class Tool:
    name: str
    description: str
    handler: object  # callable(**args) -> str
    parameters: dict = field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    risk: str = "safe"  # safe | risky | blocked
    cost: float = 1.0
    tags: tuple = ()

    def schema(self):
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
            "risk": self.risk,
            "cost": self.cost,
        }


_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


def validate_args(tool, args):
    """Raise ToolError unless ``args`` matches the tool's schema."""
    schema = tool.parameters or {}
    properties = schema.get("properties", {})
    for name in schema.get("required", []):
        if name not in args:
            raise ToolError(f"tool '{tool.name}': missing required argument '{name}'")
    if schema.get("additionalProperties") is False:
        extra = sorted(set(args) - set(properties))
        if extra:
            raise ToolError(f"tool '{tool.name}': unexpected arguments {extra}")
    for name, value in args.items():
        spec = properties.get(name)
        if not spec:
            continue
        expected = spec.get("type")
        if expected in _TYPES:
            # bool is a subclass of int; keep them distinct.
            if expected in ("integer", "number") and isinstance(value, bool):
                raise ToolError(f"tool '{tool.name}': '{name}' must be {expected}")
            if not isinstance(value, _TYPES[expected]):
                raise ToolError(
                    f"tool '{tool.name}': '{name}' must be {expected}, "
                    f"got {type(value).__name__}"
                )
        if "enum" in spec and value not in spec["enum"]:
            raise ToolError(
                f"tool '{tool.name}': '{name}' must be one of {spec['enum']}"
            )
        if expected == "string" and "maxLength" in spec and len(value) > spec["maxLength"]:
            raise ToolError(f"tool '{tool.name}': '{name}' is too long")


class ToolRegistry:
    def __init__(self):
        self._tools = {}

    def register(self, tool):
        if tool.name in self._tools:
            raise ToolError(f"tool '{tool.name}' is already registered")
        if tool.risk not in ("safe", "risky", "blocked"):
            raise ToolError(f"tool '{tool.name}': unknown risk '{tool.risk}'")
        self._tools[tool.name] = tool
        return tool

    def get(self, name):
        return self._tools.get(name)

    def names(self):
        return sorted(self._tools)

    def __contains__(self, name):
        return name in self._tools

    def __len__(self):
        return len(self._tools)

    def schemas(self):
        return [self._tools[name].schema() for name in self.names()]

    def call(self, name, args=None):
        tool = self._tools.get(name)
        if tool is None:
            raise ToolError(f"unknown tool '{name}'")
        args = dict(args or {})
        validate_args(tool, args)
        return str(tool.handler(**args))


# --- Built-in local tools (no network, no side effects beyond returning
# a string; the two "risky" ones only simulate the action so the
# approval flow can be exercised safely). ---

_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _eval_expr(node):
    if isinstance(node, ast.Expression):
        return _eval_expr(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval_expr(node.left), _eval_expr(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval_expr(node.operand))
    raise ToolError("calculator: only numbers and + - * / // % ** ( ) are allowed")


def _calculator(expression):
    try:
        value = _eval_expr(ast.parse(expression, mode="eval"))
    except ZeroDivisionError:
        raise ToolError("calculator: division by zero")
    except SyntaxError:
        raise ToolError(f"calculator: cannot parse {expression!r}")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


def _summarise(text, max_sentences=2):
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]
    return " ".join(sentences[:max_sentences]) or text.strip()


def _obj(properties, required):
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def default_registry():
    """A small set of safe local tools plus two simulated risky ones."""
    registry = ToolRegistry()
    registry.register(Tool(
        "echo", "Return the given text unchanged.",
        lambda text: text,
        _obj({"text": {"type": "string", "maxLength": 2000}}, ["text"]),
        tags=("text",),
    ))
    registry.register(Tool(
        "calculator", "Evaluate a basic arithmetic expression safely.",
        _calculator,
        _obj({"expression": {"type": "string", "maxLength": 200}}, ["expression"]),
        tags=("math",),
    ))
    registry.register(Tool(
        "word_count", "Count the words in a piece of text.",
        lambda text: str(len(text.split())),
        _obj({"text": {"type": "string", "maxLength": 10000}}, ["text"]),
        tags=("text",),
    ))
    registry.register(Tool(
        "summarise", "Extractive summary: the first N sentences of the text.",
        _summarise,
        _obj(
            {
                "text": {"type": "string", "maxLength": 10000},
                "max_sentences": {"type": "integer"},
            },
            ["text"],
        ),
        tags=("text", "writing"),
    ))
    registry.register(Tool(
        "slugify", "Turn text into a lowercase hyphenated slug.",
        lambda text: re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-"),
        _obj({"text": {"type": "string", "maxLength": 500}}, ["text"]),
        tags=("text", "writing"),
    ))
    registry.register(Tool(
        "send_message",
        "Simulated send (no real message leaves the machine). Risky: "
        "needs human approval before it runs.",
        lambda recipient, message: f"queued message to {recipient}: {message}",
        _obj(
            {
                "recipient": {"type": "string", "maxLength": 200},
                "message": {"type": "string", "maxLength": 2000},
            },
            ["recipient", "message"],
        ),
        risk="risky",
        tags=("communication",),
    ))
    registry.register(Tool(
        "delete_note",
        "Simulated delete of a named note. Risky: needs human approval.",
        lambda name: f"deleted note '{name}' (simulated)",
        _obj({"name": {"type": "string", "maxLength": 200}}, ["name"]),
        risk="risky",
        tags=("notes",),
    ))
    return registry
