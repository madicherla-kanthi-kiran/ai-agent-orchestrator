# Benchmarks

Measured locally on 2026-12-21 (Python 3.12, single machine, synthetic/local workloads). These are reproducibility checks, not production capacity claims; rerun the command on your hardware before quoting a number.

`python scripts/benchmark.py`

```
execute: 2000 goals (3 steps each) in 0.150s = 13307 goals/s
dry-run: 2000 goals (3 steps each) in 0.077s = 25875 goals/s
```

Test suite: `46 passed in 0.28s` (`python -m pytest -q`). Dry-run skips tool execution, so the gap between the two rows is the cost of the execution path, not model latency — no external model is called.
