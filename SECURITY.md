# Security Policy — AI Agent Orchestrator

- **Zero Dynamic Eval**: Dispatch tools strictly via registered `Executor.tools` functions; never execute raw shell commands or `eval()`.
- **Pre-Execution Safety Gate**: `BLOCKED` patterns (`rm -rf`, `drop table`, `format disk`) halt immediately; `RISKY` patterns require explicit `SafetyGate.confirm` callback approval.
- **Step Execution Budgets**: `Orchestrator.max_steps` bounds runaway multi-step plans.
- **Dry-Run Mode**: Previews every verdict without invoking side-effecting handlers.
