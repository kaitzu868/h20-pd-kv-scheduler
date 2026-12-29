"""Regression checks for the source layout and its isolated deployment copy."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts.stage import ROOT, data_files, stage


class DeploymentLayout(unittest.TestCase):
    def test_all_frozen_inputs(self):
        paths = list(data_files())
        self.assertEqual(len(set(paths)), 55)
        self.assertIn("docs/benchmarks/p2_correctness/verification.json", paths)
        self.assertIn("docs/benchmarks/p5_locality/nsys.csv", paths)

    def test_staged_sources_and_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab = stage(Path(tmp) / "lab")
            mapping = json.loads((ROOT / "scripts/layout.json").read_text(encoding="utf8"))
            for dest, source in mapping.items():
                self.assertEqual((lab / dest).read_bytes(), (ROOT / source).read_bytes(), dest)
            manifest = json.loads((lab / "pair_manifest.json").read_text(encoding="utf8"))
            for name, digest in manifest["reference"].items():
                data = (lab / "实验记录/P1实测/p1c64/smoke" / name).read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
            self.assertFalse((lab / "runs").exists())
            self.assertFalse((lab / "out").exists())

    def test_trace_names_survive_staging(self):
        with tempfile.TemporaryDirectory() as tmp:
            lab = stage(Path(tmp) / "lab", minimal=True)
            source = ROOT / "scripts/traces"
            expected = {p.name: p.read_bytes() for p in source.glob("*.json")}
            self.assertEqual(len(expected), 10)
            staged = {p.name: p.read_bytes() for p in (lab / "traces").glob("*.json")}
            self.assertEqual(staged, expected)

    def test_existing_workspace_is_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "campaign.py"
            marker.write_bytes(b"existing")
            with self.assertRaises(FileExistsError):
                stage(tmp)
            self.assertEqual(marker.read_bytes(), b"existing")
