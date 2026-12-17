"""Benchmark: plan+gate+execute throughput, dry-run overhead."""
import sys, time, pathlib
sys.path.insert(0,str(pathlib.Path(__file__).parents[1]))
from orchestrator.core import Orchestrator
for label, orch in [("execute",Orchestrator()),("dry-run",Orchestrator(dry_run=True))]:
    n=2000; t=time.perf_counter()
    for _ in range(n): orch.run_goal("open notes then summarise then archive")
    dt=time.perf_counter()-t
    print(f"{label}: {n} goals (3 steps each) in {dt:.3f}s = {n/dt:.0f} goals/s")
