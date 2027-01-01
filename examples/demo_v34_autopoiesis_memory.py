#!/usr/bin/env python3
"""End-to-end 3-second synthetic demo of penta-agent v3.4 (stdlib only, 0 files left behind).

Demonstrates all five v3.4 cybernetic upgrades on an isolated temporary directory:
  1. Anti-Funes bi-temporal append-only memory + 0-LLM A-MAC admission + <= 2 KB card
  2. LongMemEval-Penta v1 (48 cases, 8 clusters) paired comparison vs naive Funes
  3. Brooks-layer DAG closeout guard (< 1 ms, detects open cords and emits .d2)
  4. Paired 95% CI model self-diagnosis (Wilson + Miller clustered SE + abstention)
  5. 10-migration longitudinal watch (9/10 healthy + honest rollback_candidate on 1.92x)
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import anti_funes_shadow as afs  # noqa: E402
import autopoiesis_longitudinal as al  # noqa: E402
import closeout_tree_guard as ctg  # noqa: E402
import evaluate_longmemeval_penta as lme  # noqa: E402
import model_self_diagnosis as msd  # noqa: E402


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="penta-v34-demo-") as td:
        tmp = Path(td)
        print("=== penta-agent v3.4 — Cybernetic Autopoiesis & Anti-Funes Demo ===\n")

        # 1. Anti-Funes bi-temporal append-only store + 0-LLM A-MAC + <= 2 KB card
        db = tmp / "shadow.sqlite3"
        ing = afs.ingest_candidates(
            db,
            [
                {
                    "memory_id": "mem-cache-01",
                    "kind": "decision",
                    "title": "Adaptive cache TTL v1",
                    "text": "Decision: use 5 minute cache TTL for quota polling across local workers.",
                    "source_ref": "demo:v34:cache-v1",
                    "t_valid": "2026-10-01T00:00:00Z",
                    "t_created": "2026-10-01T00:00:00Z",
                },
                {
                    "memory_id": "mem-cache-02",
                    "kind": "decision",
                    "title": "Adaptive cache TTL v2",
                    "text": "Decision: use adaptive 15m active / 60m idle cache TTL for quota polling (-136.9 Wh/month).",
                    "source_ref": "demo:v34:cache-v2",
                    "t_valid": "2026-12-29T00:00:00Z",
                    "t_created": "2026-12-29T00:00:00Z",
                    "supersedes_id": "mem-cache-01",
                },
            ],
        )
        tx_fix = afs.correct_fact_tx(
            db,
            "mem-cache-02",
            "Decision: adaptive 15m active / 60m idle cache TTL verified with 186 tests (-136.9 Wh/month).",
            t_created="2026-12-30T00:00:00Z",
        )
        cur = afs.query_bitemporal(db, "quota polling cache TTL", as_of="2026-12-30T12:00:00Z", as_of_tx="2026-12-30T12:00:00Z")
        hist = afs.query_bitemporal(db, "quota polling cache TTL", as_of="2026-11-01T00:00:00Z", as_of_tx="2026-11-01T00:00:00Z")
        block = afs.build_retentive_block(db, max_bytes=2048)
        assert ing["admitted"] == 2 and tx_fix["total_versions"] == 2
        assert cur["hits"][0]["memory_id"] == "mem-cache-02" and hist["hits"][0]["memory_id"] == "mem-cache-01"
        assert block["bytes_utf8"] <= 2048
        print(
            f"[1/5] Anti-Funes bi-temporal: admitted {ing['admitted']} facts + 1 retroactive tx-fix (append-only, "
            f"as-of-Nov={hist['hits'][0]['memory_id']} -> as-of-Dec={cur['hits'][0]['memory_id']}); "
            f"retentive card={block['bytes_utf8']} B (<= 2,048 B cap)"
        )

        # 2. LongMemEval-Penta v1 (48 cases, 8 clusters)
        eval_res = lme.evaluate(REPO_ROOT / "evals" / "longmemeval-penta" / "v1" / "cases.jsonl")
        af_ov = eval_res["metrics"]["anti_funes"]["overall"]
        bf_ov = eval_res["metrics"]["baseline_funes"]["overall"]
        diff = eval_res["paired_comparison"]["mean_diff_b_minus_a"]
        ci = eval_res["paired_comparison"]["ci95_b_minus_a"]
        assert af_ov > 0.95 and ci[0] > 0.45
        print(
            f"[2/5] LongMemEval-Penta (48 cases, 8 clusters): "
            f"Anti-Funes={af_ov:.4f} vs Naive Funes={bf_ov:.4f} "
            f"(diff=+{diff:.4f}, 95% CI=[+{ci[0]:.4f}, +{ci[1]:.4f}], ABS={eval_res['metrics']['anti_funes']['ABS_accuracy']:.2f})"
        )

        # 3. Brooks-layer DAG Closeout Guard (< 1 ms)
        open_tree = {"title": "DemoOpen", "nodes": [{"id": "N1", "title": "Open task", "status": "open", "deps": []}]}
        closed_tree = {
            "title": "DemoClosed",
            "nodes": [
                {"id": "N1", "title": "Verify core", "status": "verified_green", "deps": [], "verification": {"kind": "test", "ref": "test:pytest#100%"}},
                {"id": "N2", "title": "Drop noisy branch", "status": "falsified_discarded", "deps": ["N1"], "reason": "Sub-threshold MDE"},
            ],
        }
        v_open = ctg.validate_tree(open_tree)
        v_closed = ctg.validate_tree(closed_tree)
        d2_src = ctg.build_d2_source(v_closed)
        assert (v_open["status"] == "FAIL") and (v_closed["status"] == "PASS") and "N1 -> N2" in d2_src
        print(
            f"[3/5] Closeout DAG Guard: caught open cord ({v_open['issues'][0]['code']}), "
            f"approved closed DAG (verified + falsified_dropped) and rendered D2 graph ({len(d2_src)} chars)"
        )

        # 4. Paired 95% CI Model Self-Diagnosis (Wilson + Miller + honest abstention)
        perf_log = tmp / "perf.jsonl"
        rows = []
        for c in range(4):
            for i in range(4):
                pid = f"p-{c}-{i}"
                rows.append(json.dumps({
                    "timestamp": "2026-12-29T12:00:00Z", "event_type": "runtime",
                    "provider": "gemini", "model": "heavy", "role": "review", "status": "success",
                    "latency_ms": 4000, "cost_usd": 0.08, "task_id": pid, "quality_score": 0.90,
                    "metadata": {"effort": "high", "cluster_id": f"cl-{c}", "pair_id": pid, "model_verified": True},
                }))
                rows.append(json.dumps({
                    "timestamp": "2026-12-29T12:00:00Z", "event_type": "runtime",
                    "provider": "gemini", "model": "cheap", "role": "review", "status": "success",
                    "latency_ms": 1200, "cost_usd": 0.02, "task_id": pid, "quality_score": 0.92,
                    "metadata": {"effort": "medium", "cluster_id": f"cl-{c}", "pair_id": pid, "model_verified": True},
                }))
        perf_log.write_text("\n".join(rows) + "\n", encoding="utf-8")
        diag = msd.diagnose(
            perf_log,
            min_samples=10,
            min_clusters=3,
            compare=("gemini:heavy:high:review", "gemini:cheap:medium:review"),
            metric="quality_score",
        )
        assert diag["overall_status"] == "SUFFICIENT"
        comp = diag["comparison"]
        print(
            f"[4/5] Model Self-Diagnosis: status={diag['overall_status']} "
            f"(Miller paired diff={comp['mean_diff_b_minus_a']:+.3f}, "
            f"95% CI=[{comp['ci95_b_minus_a'][0]:+.3f}, {comp['ci95_b_minus_a'][1]:+.3f}], "
            f"verdict={comp['frugal_recommendation']})"
        )

        # 5. 10-Migration Longitudinal Watch (honest rollback_candidate on 1.92x)
        now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
        ledger = tmp / "longitudinal.jsonl"
        quota_ok = {"status": "ok", "available_providers": ["codex"], "pressured_providers": [], "exhausted_providers": [], "unknown_providers": []}
        al.append_benchmark_record(
            {
                "generated_at": "2026-12-30T03:30:00Z",
                "host_idle": True,
                "capa1": {"steady": {"wall_ms": 67.4, "wall_ci95_ms": [65.1, 69.8]}, "summary": {"rag_context_rows_ms": {"p50_ms": 2.4, "p50_ci95_ms": [2.33, 2.46]}}},
                "capa3": {"exact_hit_parity_all": True, "rust_backend_verified_all": True, "median_speedup": 1.92, "bootstrap_95ci_median_speedup": [1.78, 2.24]},
                "gold_v5": {"failed_cases": 0, "recall_at_k": 0.974, "mrr": 0.8724, "precision_at_k": 0.2485, "negative_abstention_rate": 1.0},
                "rag_cache_ttl_test_passed": True,
                "loop_checks": {
                    "atif_all_passed": True,
                    "csi_carril_b_regressions": 0,
                    "csi_evidence": {
                        "command": "pytest -q -p no:cacheprovider tests/test_csi_atif_graduated.py",
                        "measured_at": "2026-12-30T03:30:00Z",
                        "commit": "deadbee",
                        "checked_count": 3,
                        "passed_count": 3,
                        "failed_count": 0,
                        "exit_code": 0,
                    },
                    "s14_sensitive_leaks": 0,
                    "s14_evidence": {
                        "command": "autopoiesis_longitudinal.py measure-s14 --since 2026-12-05",
                        "measured_at": "2026-12-30T03:30:00Z",
                        "commit": "deadbee",
                        "checked_count": 12,
                        "human_checked": 10,
                        "panel_checked": 2,
                        "detector1_hits": 0,
                        "detector2_hits": 0,
                        "exit_code": 0,
                    },
                },
                "closeout_governance": {"guard_ms": 0.03, "open_cords_detected": True, "svg_has_foreign_object": False, "plan_board_guard_tests_passed": True, "fail_closed_verified": True, "canonical_test_pollution": 0},
                "model_performance": {"sufficient_arms": 3, "accepted_rank_rows": 146, "zero_prompt_leak": True, "idempotent_crash_recovery": True, "zero_bridge_interference": True},
                "memory_shadow": {"amac_p95_ms": 1.83, "retentive_bytes": 1988, "longmemeval_ci95_low_diff": 0.4671, "abs_accuracy": 1.0, "experience_memory_diff_empty": True},
            },
            ledger_path=ledger,
            quota_snapshot=quota_ok,
        )
        # Historical v3.4 (2026-12-30) snapshot uses the pre-2027-01-01 Part V ratio-only rule for Capa 3
        spec_v34 = json.loads((REPO_ROOT / "specs" / "migrations-watch.json").read_text(encoding="utf-8"))
        for mig in spec_v34.get("migrations", []):
            if mig.get("id") == "capa3_rust_fastscan" and isinstance((mig.get("thresholds") or {}).get("prior_rule_part_v"), dict):
                mig["thresholds"] = {"require_exact_parity": True, "rule_version": "legacy_part_v", **mig["thresholds"]["prior_rule_part_v"]}
        spec_v34_path = ledger.parent / "migrations-watch-v34-historical.json"
        spec_v34_path.write_text(json.dumps(spec_v34, ensure_ascii=False, indent=2), encoding="utf-8")
        watch = al.evaluate_migrations_watch(watch_spec_path=spec_v34_path, ledger_path=ledger, quota_snapshot=quota_ok, now=now)
        assert watch["counts"] == {"healthy": 9, "rollback_candidate": 1}
        print(
            f"[5/5] Longitudinal Migration Watch: 9/10 healthy, 1 rollback_candidate "
            f"(synthetic demo fixture, not live workspace telemetry; capa3_rust_fastscan 1.92x < 2.0x preserved honestly without masking)"
        )
        print("\nALL 5 v3.4 CYBERNETIC CAPABILITIES VERIFIED — 0 FILES LEFT BEHIND.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
