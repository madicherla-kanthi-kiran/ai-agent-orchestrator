"""Deployment config stays present, secret-free and honest.

Text-level checks only (no YAML/TOML parser dependency, works on 3.10+).
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


class DeployConfigTest(unittest.TestCase):
    def test_deploy_doc_and_health_script_exist(self):
        self.assertIn("free", read("docs/DEPLOY_FREE.md").lower())
        self.assertIn("health", read("scripts/health_check.py").lower())

    def test_dockerfile_is_non_root_with_healthcheck(self):
        dockerfile = read("Dockerfile")
        self.assertIn("USER appuser", dockerfile)
        self.assertIn("HEALTHCHECK", dockerfile)
        self.assertIn("${PORT", dockerfile)
    
    def test_render_blueprint_uses_health_endpoint(self):
        self.assertIn("healthCheckPath: /health", read("render.yaml"))
        self.assertIn("plan: free", read("render.yaml"))

    def test_no_obvious_secrets_in_deploy_files(self):
        candidates = [ROOT / "docs/DEPLOY_FREE.md", ROOT / "scripts/health_check.py"]
        candidates += list((ROOT / "deploy").rglob("*")) if (ROOT / "deploy").exists() else []
        for path in candidates:
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="ignore")
                self.assertNotIn("BEGIN " + "PRIVATE KEY", text, str(path))
                self.assertNotIn("ghp" + "_", text, str(path))  # split: avoid scanner false positive


if __name__ == "__main__":
    unittest.main()
