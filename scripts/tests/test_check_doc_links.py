import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "check-doc-links.py"


class CheckDocLinksTests(unittest.TestCase):
    def _run_in_copy(self, temp_root: Path) -> subprocess.CompletedProcess:
        scripts_dir = temp_root / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        script_copy = scripts_dir / "check-doc-links.py"
        script_copy.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(script_copy)],
            cwd=str(temp_root),
            text=True,
            capture_output=True,
        )

    def test_ignores_local_laterna_owner_but_checks_tracked_docs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "docs").mkdir()
            (root / "docs" / "OK.md").write_text("# OK\n", encoding="utf-8")
            (root / "README.md").write_text("[ok](docs/OK.md)\n", encoding="utf-8")
            (root / ".laterna-owner").mkdir()
            (root / ".laterna-owner" / "OWNER_CONTEXT.md").write_text(
                "[external-missing](../nonexistent/PRIVATE.md)\n", encoding="utf-8"
            )
            res = self._run_in_copy(root)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("PASS: 1 local Markdown links", res.stdout)

    def test_broken_tracked_link_still_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "README.md").write_text("[broken](docs/MISSING.md)\n", encoding="utf-8")
            res = self._run_in_copy(root)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("README.md: missing docs/MISSING.md", res.stderr)


if __name__ == "__main__":
    unittest.main()
