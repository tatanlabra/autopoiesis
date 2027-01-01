#!/usr/bin/env python3
"""Reproduce Part V statistical intervals and longitudinal verdict from anonymized numeric vectors.

Reads `examples/part_v_published_metrics.json` (zero private text, paths, or query strings),
recomputes:
1. Paired percentile bootstrap 95% CIs (4,000 draws, seed 42) for Layer 3 Run 3 (idle warm cache):
   Python median, Rust median, paired saving, and median speedup ratio.
2. Exact two-sided binomial sign test p-value (10/10 Rust wins -> p = 0.001953).
3. 95% Wilson score binomial confidence interval on gold v5 negative abstention (15/15 -> [0.7961, 1.0000]).
4. Longitudinal watch verdict via `scripts/autopoiesis_longitudinal.py` + `specs/migrations-watch.json`
   confirming automatic `rollback_candidate` flagging when idle speedup drops to 1.92x (< 2.0x).
"""
from __future__ import annotations

import json
import math
import random
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import autopoiesis_longitudinal as al  # noqa: E402


def bootstrap_median_ci(values: list[float], *, draws: int = 4000, seed: int = 42) -> tuple[float, float]:
    rng = random.Random(seed)
    n = len(values)
    boots = sorted(statistics.median(rng.choices(values, k=n)) for _ in range(draws))
    lo = boots[int(0.025 * (draws - 1))]
    hi = boots[int(0.975 * (draws - 1))]
    return round(lo, 2), round(hi, 2)


def exact_two_sided_sign_test(wins: int, n: int) -> float:
    k = min(wins, n - wins)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / (2**n)
    return round(min(1.0, 2.0 * tail), 6)


def wilson_ci95(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float]:
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)


def verify_all(metrics_path: Path | None = None) -> dict[str, Any]:
    path = metrics_path or (REPO_ROOT / "examples" / "part_v_published_metrics.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    cfg = data["bootstrap_config"]
    draws, seed = int(cfg["draws"]), int(cfg["seed"])

    run3 = data["capa3_run3_idle_warm"]
    pairs = run3["pairs"]
    py_vals = [float(p["py_ms"]) for p in pairs]
    rust_vals = [float(p["rust_ms"]) for p in pairs]
    deltas = [py - ru for py, ru in zip(py_vals, rust_vals)]
    speedups = [py / ru for py, ru in zip(py_vals, rust_vals)]
    wins = sum(1 for py, ru in zip(py_vals, rust_vals) if ru < py)

    # Note: seed=42 independent draws matching bench_pareto_idle.py order
    py_med = round(statistics.median(py_vals), 2)
    py_ci = list(bootstrap_median_ci(py_vals, draws=draws, seed=seed))
    rust_med = round(statistics.median(rust_vals), 2)
    rust_ci = list(bootstrap_median_ci(rust_vals, draws=draws, seed=seed))
    delta_med = round(statistics.median(deltas), 2)
    delta_ci = list(bootstrap_median_ci(deltas, draws=draws, seed=seed))
    sp_med = round(statistics.median(speedups), 2)
    sp_ci = list(bootstrap_median_ci(speedups, draws=draws, seed=seed))
    sign_p = exact_two_sided_sign_test(wins, len(pairs))

    # Wilson 95% CI on gold v5 negative abstentions (15/15)
    gv5 = data["gold_v5_abstention"]
    wilson = list(wilson_ci95(int(gv5["negative_abstentions"]), int(gv5["negative_queries"])))

    # Feed Run 3 directly into autopoiesis_longitudinal.evaluate_migrations_watch()
    synthetic_ledger_row = {
        "schema_version": 1,
        "recorded_at": run3["recorded_at"],
        "host_idle": True,
        "capa3": {
            "n_queries": len(pairs),
            "rust_backend_verified_all": True,
            "exact_hit_parity_all": all(bool(p["exact_parity"]) for p in pairs),
            "py_median_ms": py_med,
            "rust_median_ms": rust_med,
            "median_speedup": sp_med,
            "bootstrap_95ci_median_speedup": sp_ci,
            "wins_rust_faster": wins,
            "sign_test_p_value": sign_p,
        },
    }
    watch_spec = REPO_ROOT / "specs" / "migrations-watch.json"
    eval_now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)
    # Evaluate using the real longitudinal evaluator with the historical Part V (2026-12-28)
    # ratio-only thresholds preserved in prior_rule_part_v (before the 2027-01-01 human rule 3.1 change).
    spec_data = json.loads(watch_spec.read_text(encoding="utf-8"))
    capa3_item = dict(next(m for m in spec_data["migrations"] if m["id"] == "capa3_rust_fastscan"))
    prior_rule = (capa3_item.get("thresholds") or {}).get("prior_rule_part_v")
    if isinstance(prior_rule, dict):
        capa3_item["thresholds"] = {"require_exact_parity": True, "rule_version": "legacy_part_v", **prior_rule}
    watch_verdict = al._eval_capa3(capa3_item, [synthetic_ledger_row], eval_now)

    exp = run3["published_expectations"]
    checks = {
        "py_median_ms": (py_med, exp["py_median_ms"], abs(py_med - exp["py_median_ms"]) <= 0.02),
        "py_median_ci95_ms": (py_ci, exp["py_median_ci95_ms"], all(abs(a - b) <= 0.02 for a, b in zip(py_ci, exp["py_median_ci95_ms"]))),
        "rust_median_ms": (rust_med, exp["rust_median_ms"], abs(rust_med - exp["rust_median_ms"]) <= 0.02),
        "rust_median_ci95_ms": (rust_ci, exp["rust_median_ci95_ms"], all(abs(a - b) <= 0.02 for a, b in zip(rust_ci, exp["rust_median_ci95_ms"]))),
        "delta_median_ms": (delta_med, exp["delta_median_ms"], abs(delta_med - exp["delta_median_ms"]) <= 0.05),
        "delta_median_ci95_ms": (delta_ci, exp["delta_median_ci95_ms"], all(abs(a - b) <= 0.05 for a, b in zip(delta_ci, exp["delta_median_ci95_ms"]))),
        "median_speedup": (sp_med, exp["median_speedup"], abs(sp_med - exp["median_speedup"]) <= 0.01),
        "speedup_ci95": (sp_ci, exp["speedup_ci95"], all(abs(a - b) <= 0.02 for a, b in zip(sp_ci, exp["speedup_ci95"]))),
        "sign_test_p_value": (sign_p, exp["sign_test_p_value"], abs(sign_p - exp["sign_test_p_value"]) <= 1e-6),
        "gold_v5_wilson_ci95": (wilson, gv5["published_wilson_ci95"], all(abs(a - b) <= 0.0002 for a, b in zip(wilson, gv5["published_wilson_ci95"]))),
        "watch_verdict": (watch_verdict["state"], exp["expected_watch_status"], watch_verdict["state"] == exp["expected_watch_status"]),
    }
    all_ok = all(ok for _, _, ok in checks.values())
    return {
        "ok": all_ok,
        "computed": {
            "py_median_ms": py_med,
            "py_median_ci95_ms": py_ci,
            "rust_median_ms": rust_med,
            "rust_median_ci95_ms": rust_ci,
            "delta_median_ms": delta_med,
            "delta_median_ci95_ms": delta_ci,
            "median_speedup": sp_med,
            "speedup_ci95": sp_ci,
            "wins_rust_faster": wins,
            "sign_test_p_value": sign_p,
            "gold_v5_wilson_ci95": wilson,
            "watch_status": watch_verdict["state"],
            "watch_reason": watch_verdict["reason"],
        },
        "checks": {k: {"got": g, "expected": e, "pass": ok} for k, (g, e, ok) in checks.items()},
    }


def main() -> int:
    res = verify_all()
    print("=== Part V Published Statistics Verification ===")
    for name, info in res["checks"].items():
        tag = "PASS" if info["pass"] else "FAIL"
        print(f"  [{tag}] {name}: computed={info['got']} expected={info['expected']}")
    print(f"  Monitor verdict: {res['computed']['watch_status']} — {res['computed']['watch_reason']}")
    print(f"Overall: {'OK (all published numbers reproduced)' if res['ok'] else 'FAILED'}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
