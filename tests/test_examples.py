"""Every documented example must run from the repository root.

Regression guard: approval_flow.py and custom_tool.py once crashed
with ModuleNotFoundError when run exactly as the README describes,
because the package was not installed and the script directory, not
the repository root, was on sys.path.
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = [
    "approval_flow.py",
    "custom_tool.py",
    "checkpoint_resume.py",
    "free_tier_demo.py",
]


def test_documented_examples_run_from_repo_root():
    for name in EXAMPLES:
        result = subprocess.run(
            [sys.executable, f"examples/{name}"],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        assert result.returncode == 0, f"{name} failed:\n{result.stderr}"
        assert result.stdout.strip(), f"{name} produced no output"
