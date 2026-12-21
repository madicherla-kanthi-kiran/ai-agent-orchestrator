# Examples

Run from the repository root:

```bash
python examples/approval_flow.py
python examples/custom_tool.py
python demo.py
```

- `approval_flow.py` — a risky simulated send pauses for human approval,
  resumes after approval, and verifies the hash-chained audit log.
- `custom_tool.py` — registering a typed local tool with a JSON-schema-style
  argument contract, then running it through planner, router and guardrails.

Both examples are local and dependency-free; risky built-in tools simulate
their action instead of sending or deleting anything.
