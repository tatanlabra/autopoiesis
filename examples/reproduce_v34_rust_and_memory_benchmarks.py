#!/usr/bin/env python3
"""Reproduce and verify all published v3.4 Anti-Funes, RAPL, and Split-Conformal statistics.

Runs on Python 3.11+ stdlib only against `examples/v34_published_benchmarks.json`
and `evals/longmemeval-penta/v1/cases.jsonl`. Exits 0 only when every live recomputed
metric, confidence interval, and finite-sample Split-Conformal proof matches.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import evaluate_longmemeval_penta as lme  # noqa: E402


def split_conformal_finite_rank(n_calib: int, alpha_branch: float) -> int:
    """Exact finite-sample split-conformal order statistic k = ceil((n+1)*(1 - alpha_branch))."""
    return math.ceil((n_calib + 1) * (1.0 - alpha_branch))


def min_negatives_for_finite_quantile(alpha_total: float, branches: int = 2) -> int:
    """Smallest n such that ceil((n+1)*(1 - alpha_total/branches)) <= n."""
    alpha_branch = alpha_total / branches
    n = 1
    while split_conformal_finite_rank(n, alpha_branch) > n:
        n += 1
    return n


def verify_all(benchmarks_path: Path | None = None) -> dict[str, Any]:
    path = benchmarks_path or (REPO_ROOT / "examples" / "v34_published_benchmarks.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    checks: dict[str, bool] = {}

    # 1. Live re-execution of LongMemEval-Penta v1 (48 cases, 8 clusters)
    lm_spec = data["longmemeval_penta_v1"]
    live = lme.evaluate(REPO_ROOT / lm_spec["cases_file"])
    exp = lm_spec["expected"]
    checks["longmemeval_total_cases_48"] = live["total_cases"] == 48
    checks["longmemeval_baseline_matches"] = abs(live["metrics"]["baseline_funes"]["overall"] - exp["baseline_funes_overall"]) < 1e-5
    checks["longmemeval_antifunes_matches"] = abs(live["metrics"]["anti_funes"]["overall"] - exp["anti_funes_overall"]) < 1e-5
    checks["longmemeval_diff_matches"] = abs(live["paired_comparison"]["mean_diff_b_minus_a"] - exp["paired_diff"]) < 1e-5
    checks["longmemeval_ci95_low_matches"] = abs(live["paired_comparison"]["ci95_b_minus_a"][0] - exp["cluster_ci95_low"]) < 1e-4
    checks["longmemeval_ci95_high_matches"] = abs(live["paired_comparison"]["ci95_b_minus_a"][1] - exp["cluster_ci95_high"]) < 1e-4
    checks["longmemeval_abs_100pct"] = live["metrics"]["anti_funes"]["ABS_accuracy"] == 1.0

    # 2. Verify RAPL Two-Level Decision Rule consistency (0/4 Rust candidates clear Level-2 bar)
    rapl = data["rapl_two_level_audit"]
    mde_wh = float(rapl["level2_energy_mde_wh_month"])
    mde_cpu = float(rapl["level2_cpu_mde_min_month"])
    clearing_rust = [
        c["component"]
        for c in rapl["rust_candidates"]
        if c["rust_residual_ci95_wh"][0] >= mde_wh or c["rust_residual_cpu_min_month"] >= mde_cpu
    ]
    checks["rapl_zero_rust_candidates_clear_level2"] = len(clearing_rust) == 0
    mail = next(c for c in rapl["rust_candidates"] if c["component"] == "mail_poller")
    checks["rapl_mail_poller_crosses_10wh_frontier"] = (
        mail["rust_residual_vs_py_opt_wh_month"] >= mde_wh and mail["rust_residual_ci95_wh"][0] < mde_wh
    )

    # 3. Verify finite-sample Split-Conformal Bonferroni abstention math
    rc = data["recall_calibration_autopsy"]
    alpha = float(rc["conformal_alpha"])
    branches = int(rc["conformal_branches"])
    n_cur = int(rc["current_negatives_n"])
    rank_cur = split_conformal_finite_rank(n_cur, alpha / branches)
    min_n = min_negatives_for_finite_quantile(alpha, branches)
    checks["conformal_n15_yields_infinite_threshold"] = rank_cur > n_cur
    checks["conformal_min_negatives_is_39"] = min_n == int(rc["min_negatives_required_for_finite_bonferroni_quantile"]) == 39

    # 4. Exact memory matrix footprint check: 2310 * 1024 * 4 bytes = 9.0234375 MiB
    expected_mib = round((rc["corpus_chunks"] * rc["embedding_dim"] * 4) / (1024 * 1024), 2)
    checks["exact_matrix_size_9_02_mib"] = abs(expected_mib - float(rc["exact_matrix_mb"])) < 0.01

    return {
        "ok": all(checks.values()),
        "checks": checks,
        "computed": {
            "longmemeval_anti_funes": live["metrics"]["anti_funes"]["overall"],
            "longmemeval_baseline_funes": live["metrics"]["baseline_funes"]["overall"],
            "longmemeval_diff": live["paired_comparison"]["mean_diff_b_minus_a"],
            "longmemeval_ci95": live["paired_comparison"]["ci95_b_minus_a"],
            "rapl_rust_clearing_level2": clearing_rust,
            "conformal_n15_rank_vs_n": [rank_cur, n_cur],
            "conformal_min_negatives_required": min_n,
            "exact_matrix_mib": expected_mib,
        },
    }


def main() -> int:
    res = verify_all()
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
