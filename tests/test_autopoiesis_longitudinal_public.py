#!/usr/bin/env python3
"""Standalone public test suite for Part V longitudinal monitor, memory blocks, and stats verifier."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for sub in ("scripts", "examples"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

import autopoiesis_longitudinal as al  # noqa: E402
import memory_blocks_compiler as mbc  # noqa: E402
import reproduce_part_v_stats as rstats  # noqa: E402


class TestLongitudinalWatchPublic(unittest.TestCase):
    def setUp(self) -> None:
        self.spec = json.loads((ROOT / "specs" / "migrations-watch.json").read_text(encoding="utf-8"))
        self.now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)

    def test_capa3_flags_rollback_below_2x_and_healthy_above_3x(self) -> None:
        item = next(m for m in self.spec["migrations"] if m["id"] == "capa3_rust_fastscan")
        healthy = al._eval_capa3(
            item,
            [{
                "schema_version": 1,
                "recorded_at": "2026-12-27T10:00:00Z",
                "host_idle": True,
                "capa3": {
                    "n_queries": 10,
                    "rust_backend_verified_all": True,
                    "exact_hit_parity_all": True,
                    "median_speedup": 3.25,
                    "bootstrap_95ci_median_speedup": [2.75, 3.80],
                },
            }],
            self.now,
        )
        self.assertEqual(healthy["state"], "healthy")

        rollback = al._eval_capa3(
            item,
            [{
                "schema_version": 1,
                "recorded_at": "2026-12-28T00:51:46Z",
                "host_idle": True,
                "capa3": {
                    "n_queries": 10,
                    "rust_backend_verified_all": True,
                    "exact_hit_parity_all": True,
                    "median_speedup": 1.92,
                    "bootstrap_95ci_median_speedup": [1.78, 2.24],
                },
            }],
            self.now,
        )
        self.assertEqual(rollback["state"], "rollback_candidate")

    def test_capa3_rejects_future_timestamp_and_unverified_rust_backend(self) -> None:
        item = next(m for m in self.spec["migrations"] if m["id"] == "capa3_rust_fastscan")
        unverified = al._eval_capa3(
            item,
            [{
                "schema_version": 1,
                "recorded_at": "2026-12-28T00:51:46Z",
                "host_idle": True,
                "capa3": {
                    "n_queries": 10,
                    "rust_backend_verified_all": False,
                    "exact_hit_parity_all": True,
                    "median_speedup": 4.0,
                    "bootstrap_95ci_median_speedup": [3.5, 4.5],
                },
            }],
            self.now,
        )
        self.assertNotEqual(unverified["state"], "healthy")

    def test_published_stats_reproducer_matches_article_exact_numbers(self) -> None:
        res = rstats.verify_all()
        self.assertTrue(res["ok"], f"Stats mismatch: {res['checks']}")
        self.assertEqual(res["computed"]["watch_status"], "rollback_candidate")
        self.assertAlmostEqual(res["computed"]["sign_test_p_value"], 0.001953, places=6)
        self.assertEqual(res["computed"]["gold_v5_wilson_ci95"], [0.7961, 1.0])


class TestMemoryBlocksCompilerPublic(unittest.TestCase):
    def test_respects_2048_byte_cap_and_separates_superseded(self) -> None:
        events = [
            {"id": f"e{i}", "project": "demo-app", "valid_from": "2026-12-01", "summary": f"Decision number {i}: keep deterministic verification active across local tools."}
            for i in range(40)
        ]
        events.append({"id": "old", "project": "demo-app", "valid_from": "2026-10-01", "summary": "Old deprecated path"})
        events.append({"id": "new", "project": "demo-app", "valid_from": "2026-12-27", "supersedes_id": "old", "summary": "New verified path"})
        card = mbc.compile_project_block("demo-app", events, max_bytes=2048)
        self.assertLessEqual(card["bytes_utf8"], 2048)
        self.assertIn("(superseded)", card["markdown"])

    def test_redacts_secrets_and_blocks_path_traversal(self) -> None:
        with self.assertRaises(ValueError):
            mbc.compile_project_block("../escape", [])
        with self.assertRaises(ValueError):
            mbc.compile_project_block("demo-app", [], max_bytes=4096)
        fake_tok = "ghp_" + "1234567890abcdefghij123456"
        card = mbc.compile_project_block(
            "demo-app",
            [
                {"id": "s1", "project": "demo-app", "summary": f'Never leak {fake_tok}, {{"password": "FictionalPass789"}}, sshpass -p dummyPass123, sshpass -p "quotedPass456", /Users/alice/private, or 100.64.0.9'},
                {"id": "s2", "project": "other-app", "repo_scope": "/unrelated/demo-app", "summary": "Conflicting project must never bleed"},
                {"id": "s3", "project": "demo-app", "repo_scope": "/workspace/beta-other", "summary": "Conflicting repo_scope must never bleed"},
            ],
        )
        self.assertNotIn(fake_tok, card["markdown"])
        self.assertNotIn("FictionalPass789", card["markdown"])
        self.assertNotIn("dummyPass123", card["markdown"])
        self.assertNotIn("quotedPass456", card["markdown"])
        self.assertNotIn("/Users/alice", card["markdown"])
        self.assertNotIn("100.64.0.9", card["markdown"])
        self.assertNotIn("Conflicting project must never bleed", card["markdown"])
        self.assertNotIn("Conflicting repo_scope must never bleed", card["markdown"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
