#!/usr/bin/env python3
"""Tests for scripts/render_terminal_demo_svg.py (reproducible animated terminal SVG)."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RENDER_SCRIPT = REPO_ROOT / "scripts" / "render_terminal_demo_svg.py"
CANONICAL_SVG = REPO_ROOT / "assets" / "demo-v34-terminal.svg"


class TestRenderTerminalDemoSvg(unittest.TestCase):
    def test_generates_valid_accessible_privacy_clean_svg_from_live_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "demo.svg"
            res = subprocess.run(
                [sys.executable, str(RENDER_SCRIPT), "--out", str(out)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")
            self.assertTrue(out.is_file())
            raw = out.read_text(encoding="utf-8")
            self.assertLess(len(raw.encode("utf-8")), 40_000, "Animated SVG should stay compact (< 40 KB)")

            # Well-formed XML with no JS or foreignObject
            root = ET.fromstring(raw)
            self.assertTrue(root.tag.endswith("svg"))
            self.assertNotIn("<script", raw.lower())
            self.assertNotIn("<foreignobject", raw.lower())

            # CSS animations + reduced-motion accessibility
            self.assertIn("@keyframes", raw)
            self.assertIn("prefers-reduced-motion: reduce", raw)

            # Real numbers captured from live runs (not hardcoded stale text)
            self.assertIn("95.83%", raw)
            self.assertIn("2,048 B", raw)
            self.assertIn("level2_anti_funes_bitemporal", raw)
            self.assertIn("rollback_candidate", raw)

            # Fail-closed privacy scan
            scan = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "scan_secret_literals.py"), "--include-private-ips", str(out)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(scan.returncode, 0, scan.stdout + scan.stderr)

    def test_canonical_asset_matches_live_generator_check(self) -> None:
        self.assertTrue(CANONICAL_SVG.is_file(), f"Missing canonical SVG: {CANONICAL_SVG}")
        res = subprocess.run(
            [sys.executable, str(RENDER_SCRIPT), "--check", "--out", str(CANONICAL_SVG)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"Drift detected: {res.stdout}\n{res.stderr}")


if __name__ == "__main__":
    unittest.main()
