"""AI agent orchestrator.

Planner, router, tool registry with schemas, memory, guardrails,
human approval gate, hash-chained audit log and an eval harness —
standard library only. Optional LangGraph/CrewAI/MCP adapters live in
``orchestrator.adapters`` and are never required.
"""
from .agent import AgentRuntime, RunReport, make_runtime
from .checkpoint import Checkpoint, CheckpointError, CheckpointStore
from .free_lanes import FREE_LANES, FreeLane, LaneRouter, available_lanes
from .free_tier import FreeFirstRouter, ResponseCache, offline_response
from .mcp_gateway import (
    GatewayError, GatewayIdentity, GatewayResult, McpGateway,
    generate_api_key, hash_api_key,
)
from .ratelimit import RateDecision, SlidingWindowLimiter, TokenBucket
from .approval import ApprovalGate, ApprovalRequest
from .audit import AuditLog
from .core import Decider, Executor, Orchestrator, SafetyGate
from .evals import EvalCase, EvalReport, EvalRunner, default_cases
from .guardrails import BudgetTracker, GuardrailPolicy, classify, redact
from .memory import InMemoryMemory, JsonFileMemory, SqliteMemory
from .models import Plan, Result, Step
from .planner import Planner
from .router import Agent, Router
from .tools import Tool, ToolError, ToolRegistry, default_registry

__all__ = [
    "Agent", "AgentRuntime", "ApprovalGate", "ApprovalRequest", "AuditLog",
    "Checkpoint", "CheckpointError", "CheckpointStore", "FREE_LANES",
    "FreeFirstRouter", "FreeLane", "LaneRouter", "available_lanes",
    "GatewayError", "GatewayIdentity", "GatewayResult", "McpGateway",
    "generate_api_key", "hash_api_key",
    "RateDecision", "ResponseCache", "offline_response",
    "SlidingWindowLimiter", "TokenBucket",
    "BudgetTracker", "Decider", "EvalCase", "EvalReport", "EvalRunner",
    "Executor", "GuardrailPolicy", "InMemoryMemory", "JsonFileMemory",
    "Orchestrator", "Plan", "Planner", "Result", "Router", "RunReport",
    "SafetyGate", "SqliteMemory", "Step", "Tool", "ToolError",
    "ToolRegistry", "classify", "default_cases", "default_registry",
    "make_runtime", "redact",
]
