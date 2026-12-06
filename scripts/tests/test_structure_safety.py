import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('snapshot_manifest', ROOT / 'scripts/manifest-snapshot.py')
manifest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manifest)


class StructureSafety(unittest.TestCase):
    def test_clean_preserves_campaign_and_configuration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            shutil.copy2(ROOT / 'Makefile', root / 'Makefile')
            private = ['server/lanterna.db', 'server/uploads/avatar.png', 'server/gm_key.txt', '.env']
            for name in private + ['web/dist/index.html']:
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text('sentinel ' + name)
            subprocess.run(['make', 'clean'], cwd=root, check=True, capture_output=True)
            for name in private:
                self.assertEqual((root/name).read_text(), 'sentinel ' + name)
            self.assertFalse((root/'web/dist').exists())

    def test_manifest_works_without_git_and_records_new_doc_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'source';root.mkdir();(root/'docs').mkdir()
            (root/'CONTRIBUTING.md').write_text('technical rules')
            (root/'docs/ARCHITECTURE.md').write_text('decisions')
            report=manifest.generate(root,Path(temp)/'manifest.json')
            self.assertEqual([r['path'] for r in report['files']], ['CONTRIBUTING.md','docs/ARCHITECTURE.md'])
            self.assertFalse(report['has_git_directory'])

    def test_source_only_manifest_accepts_exact_brand_assets(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'source'
            for name in ['laterna-header.png', 'laterna-emblem-micro.png']:
                relative = Path('docs/assets/brand') / name
                target = root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / relative, target)
            report = manifest.generate(root, Path(temp) / 'manifest.json')
            self.assertEqual(len(report['files']), 2)
            self.assertFalse(report['has_git_directory'])
            target.write_bytes(target.read_bytes() + b'changed')
            with self.assertRaises(ValueError):
                manifest.generate(root, Path(temp) / 'changed.json')
            self.assertFalse((Path(temp) / 'changed.json').exists())

    def test_manifest_rejects_private_agents_at_any_depth(self):
        for name in ['AGENTS.md', 'server/AGENTS.md', 'web/AGENTS.md', 'nested/agents.md', 'AGENTS.override.md']:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                root=Path(temp)/'source';root.mkdir();target=root/name
                target.parent.mkdir(parents=True,exist_ok=True);target.write_text('synthetic private instruction')
                with self.assertRaises(ValueError):manifest.generate(root,Path(temp)/'manifest.json')

    def test_source_only_manifest_rejects_hook_tests_case_insensitively(self):
        for name in ['test_codex_hooks.py', 'scripts/tests/test_codex_hooks.py',
                     'nested/TEST_CODEX_HOOKS.PY', 'nested/TeSt_CoDeX_HoOkS.py']:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp) / 'source'
                target = root / name
                target.parent.mkdir(parents=True)
                target.write_text('synthetic private hook test')
                report = Path(temp) / 'manifest.json'
                self.assertFalse((root / '.git').exists())
                with self.assertRaises(ValueError):
                    manifest.generate(root, report)
                self.assertFalse(report.exists())
                self.assertEqual(target.read_text(), 'synthetic private hook test')

    def test_manifest_rejects_claude_and_git_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'source';root.mkdir()
            (root/'CLAUDE.md').write_text('local')
            with self.assertRaises(ValueError):manifest.generate(root,Path(temp)/'manifest.json')
            (root/'CLAUDE.md').unlink();(root/'.git').mkdir()
            with self.assertRaises(ValueError):manifest.generate(root,Path(temp)/'manifest.json')


if __name__=='__main__':unittest.main()
