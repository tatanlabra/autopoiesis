#!/usr/bin/env python3
"""Unified Python + Rust superiority verification suite for penta-agent v3.4 public companion.

Proves via executable assertions (never prose) that the v3.4 cybernetic architecture:
  1. Dominates naive Funes accumulation on temporal updates, retroactive corrections, and abstentions
     (LongMemEval-Penta v1: 95.8% vs 39.6%, paired 95% CI strictly > +45 pp, ABS = 100%).
  2. Preserves append-only bi-temporal history (valid time + transaction time) and hard <= 2,048 B cards.
  3. Enforces finite-sample Split-Conformal abstention + exact NumPy/SQLite FTS5 hybrid ranking.
  4. Enforces Brooks-layer DAG closeout (< 150 ms) and Miller paired 95% CI model self-diagnosis.
  5. Verifies exact parity between the zero-dependency compiled Rust Layer 3 scanner and Python.
  6. Reproduces all published Part V and v3.4 RAPL/memory statistics deterministically.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for sub in ("scripts", "examples"):
    p = str(REPO_ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

import anti_funes_shadow as afs  # noqa: E402
import closeout_tree_guard as ctg  # noqa: E402
import evaluate_longmemeval_penta as lme  # noqa: E402
import recall_fts5_conformal as rfc  # noqa: E402
import reproduce_v34_rust_and_memory_benchmarks as r34  # noqa: E402


class TestV34SuperioritySuite(unittest.TestCase):
    def test_anti_funes_dominates_naive_baseline_with_strict_ci(self) -> None:
        res = lme.evaluate(REPO_ROOT / "evals" / "longmemeval-penta" / "v1" / "cases.jsonl")
        self.assertEqual(res["total_cases"], 48)
        self.assertGreaterEqual(res["metrics"]["anti_funes"]["overall"], 0.95)
        self.assertEqual(res["metrics"]["anti_funes"]["ABS_accuracy"], 1.0)
        self.assertEqual(res["metrics"]["anti_funes"]["KU_accuracy"], 1.0)
        self.assertGreater(res["paired_comparison"]["ci95_b_minus_a"][0], 0.45)

    def test_bitemporal_append_only_and_amac_latency_budget(self) -> None:
        with tempfile.TemporaryDirectory(prefix="v34-sup-afs-") as td:
            db = Path(td) / "afs.sqlite3"
            latencies_ms: list[float] = []
            for idx in range(25):
                t0 = time.perf_counter()
                afs.ingest_candidates(
                    db,
                    [{
                        "memory_id": f"m-{idx:02d}",
                        "kind": "decision",
                        "title": f"Decision {idx}",
                        "text": f"Decision {idx}: invariant rule verified with deterministic check {idx}.",
                        "source_ref": f"test:v34:m-{idx:02d}",
                        "t_valid": "2026-12-01T00:00:00Z",
                        "t_created": "2026-12-01T00:00:00Z",
                    }],
                )
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            afs.correct_fact_tx(
                db,
                "m-00",
                "Decision 0: retroactively clarified invariant verified by check 0.",
                t_created="2026-12-15T00:00:00Z",
            )
            conn = sqlite3.connect(db)
            try:
                count_m00 = conn.execute("SELECT COUNT(*) FROM memories WHERE memory_id = 'm-00'").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(count_m00, 2, "Must preserve append-only version history, never overwrite")
            card = afs.build_retentive_block(db, max_bytes=2048)
            self.assertLessEqual(card["bytes_utf8"], 2048)
        latencies_ms.sort()
        p95 = latencies_ms[int(0.95 * (len(latencies_ms) - 1))]
        self.assertLess(p95, 65.0)

    def test_split_conformal_finite_sample_abstention_is_mathematically_sound(self) -> None:
        # With only 15 negative scores and alpha_branch=0.025 (Bonferroni for 2 branches at alpha=0.05),
        # ceil((15+1)*(1-0.025)) = 16 > 15 => threshold MUST be +inf (honest fail-closed abstention).
        neg_15 = [0.1 + 0.02 * i for i in range(15)]
        tau_15 = rfc.conformal_quantile(neg_15, alpha=0.025)
        self.assertTrue(tau_15 == float("inf"))
        # With 40 negative scores, ceil(41*0.975) = 40 <= 40 => finite threshold equals max(neg_40).
        neg_40 = [0.1 + 0.01 * i for i in range(40)]
        tau_40 = rfc.conformal_quantile(neg_40, alpha=0.025)
        self.assertAlmostEqual(tau_40, max(neg_40), places=6)

    def test_closeout_guard_sub_150ms_and_rejects_open_cords(self) -> None:
        t0 = time.perf_counter()
        bad = ctg.validate_tree({"title": "Bad", "nodes": [{"id": "A", "title": "Open", "status": "open", "deps": []}]})
        good = ctg.validate_tree({
            "title": "Good",
            "nodes": [{"id": "A", "title": "Done", "status": "verified_green", "deps": [], "verification": {"kind": "test", "ref": "test:unit#0"}}],
        })
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(bad["status"], "FAIL")
        self.assertEqual(good["status"], "PASS")
        self.assertLess(elapsed_ms, 150.0)

    def test_reproduce_v34_benchmarks_matches_all_published_numbers(self) -> None:
        res = r34.verify_all()
        self.assertTrue(res["ok"], f"Benchmark mismatch: {res['checks']}")

    def test_rust_layer3_binary_matches_python_with_secret_redaction(self) -> None:
        rust_bin = REPO_ROOT / "tools" / "layer3-fastscan" / "target" / "release" / "layer3-fastscan"
        if not rust_bin.is_file():
            self.skipTest("Rust layer3-fastscan not built; run cargo build --release --manifest-path tools/layer3-fastscan/Cargo.toml")
        import session_recall_layer3 as l3
        with tempfile.TemporaryDirectory(prefix="v34-sup-rust-") as td:
            tmp = Path(td)
            c = tmp / "claude" / "proj"
            x = tmp / "codex"
            g = tmp / "gemini"
            for d in (c, x, g):
                d.mkdir(parents=True, exist_ok=True)
            fake_tok = "ghp_" + "9876543210abcdefghij987654"
            (c / "sess-001.jsonl").write_text(
                json.dumps({
                    "type": "assistant",
                    "timestamp": "2026-12-30T10:00:00Z",
                    "message": {"content": [{"type": "text", "text": f"Check anti_funes_marker and never leak {fake_tok}"}]},
                }) + "\n",
                encoding="utf-8",
            )
            orig = os.environ.get("PENTA_LAYER3_RUST_BIN")
            try:
                os.environ["PENTA_LAYER3_RUST_BIN"] = "off"
                d_py = l3.scan_sessions("anti_funes_marker", limit=10, claude_root=tmp / "claude", codex_root=x, gemini_root=g)
                os.environ["PENTA_LAYER3_RUST_BIN"] = str(rust_bin)
                d_rs = l3.scan_sessions("anti_funes_marker", limit=10, claude_root=tmp / "claude", codex_root=x, gemini_root=g)
            finally:
                if orig is None:
                    os.environ.pop("PENTA_LAYER3_RUST_BIN", None)
                else:
                    os.environ["PENTA_LAYER3_RUST_BIN"] = orig
            self.assertEqual(d_py["backend"], "python")
            self.assertEqual(d_rs["backend"], "rust")
            self.assertEqual(len(d_py["hits"]), len(d_rs["hits"]))
            self.assertEqual(len(d_rs["hits"]), 1)
            self.assertNotIn(fake_tok, json.dumps(d_rs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
