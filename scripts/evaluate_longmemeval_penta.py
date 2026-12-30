#!/usr/bin/env python3
"""evaluate_longmemeval_penta.py — Evaluación pareada-clusterizada LongMemEval-Penta (KU + ABS + MR).

Compara en modo sombra 0-cuota usando el MISMO motor de recuperación productivo de
`anti_funes_shadow.py` (`retrieve_ranked_facts`) sobre los mismos casos agrupados por
`cluster_id`, sin bonificaciones artificiales en el baseline:
  - Brazo A (`baseline_funes`): `apply_bitemporal=False, apply_abstention=False`
    (memoria acumulativa sin invalidación bi-temporal ni compuerta de abstención).
  - Brazo B (`anti_funes`): `apply_bitemporal=True, apply_abstention=True`
    (invalidación bi-temporal `t_invalid IS NULL AND t_expired IS NULL` + abstención).

Reutiliza `miller_paired_clustered_stats` de `model_self_diagnosis.py` para reportar
media pareada (B - A), SE_cluster lineal, IC 95 % y MDE (80 %), cerrando además la
brecha `holdout_neg_abstention = NOT_ESTIMABLE` mediante el estrato obligatorio `ABS`.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from anti_funes_shadow import retrieve_ranked_facts  # noqa: E402
from model_self_diagnosis import miller_paired_clustered_stats  # noqa: E402

DEFAULT_CASES = ROOT / "evals" / "longmemeval-penta" / "v1" / "cases.jsonl"


def _predict_baseline_funes(query: str, facts: list[dict[str, Any]]) -> str | None:
    """Funes acumulativo: idéntico scoring léxico que Anti-Funes, pero sin invalidación ni abstención."""
    hits = retrieve_ranked_facts(
        query,
        facts,
        apply_bitemporal=False,
        apply_abstention=False,
        limit=1,
    )
    return str(hits[0]["memory_id"]) if hits else None


def _predict_anti_funes(query: str, facts: list[dict[str, Any]], *, abs_threshold: float = 0.24) -> str | None:
    """Anti-Funes productivo: mismo scoring léxico + filtro bi-temporal + compuerta de abstención."""
    hits = retrieve_ranked_facts(
        query,
        facts,
        apply_bitemporal=True,
        apply_abstention=True,
        abs_threshold=abs_threshold,
        limit=1,
    )
    return str(hits[0]["memory_id"]) if hits else None


def _grade(pred: str | None, case: dict[str, Any]) -> float:
    expected = case.get("expected_id")
    forbidden = set(case.get("forbidden_ids") or [])
    if expected is None:
        return 1.0 if pred is None else 0.0
    if pred in forbidden:
        return 0.0
    return 1.0 if pred == expected else 0.0


def evaluate(cases_path: Path, *, abs_threshold: float = 0.24) -> dict[str, Any]:
    cases = [json.loads(ln) for ln in cases_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    stratum_counts = Counter(str(c.get("stratum") or "UNKNOWN") for c in cases)

    pairs: list[tuple[str, float, float]] = []
    by_stratum_a: dict[str, list[float]] = {}
    by_stratum_b: dict[str, list[float]] = {}

    for case in cases:
        st = str(case.get("stratum") or "UNKNOWN")
        cid = str(case.get("cluster_id") or case.get("case_id"))
        pred_a = _predict_baseline_funes(case["query"], case.get("facts") or [])
        pred_b = _predict_anti_funes(case["query"], case.get("facts") or [], abs_threshold=abs_threshold)
        score_a = _grade(pred_a, case)
        score_b = _grade(pred_b, case)
        pairs.append((cid, score_a, score_b))
        by_stratum_a.setdefault(st, []).append(score_a)
        by_stratum_b.setdefault(st, []).append(score_b)

    stats = miller_paired_clustered_stats(pairs)
    metrics_a = {"overall": stats["mean_a"]}
    metrics_b = {"overall": stats["mean_b"]}
    for st in sorted(stratum_counts):
        vals_a = by_stratum_a.get(st) or []
        vals_b = by_stratum_b.get(st) or []
        metrics_a[f"{st}_accuracy"] = round(sum(vals_a) / len(vals_a), 6) if vals_a else None
        metrics_b[f"{st}_accuracy"] = round(sum(vals_b) / len(vals_b), 6) if vals_b else None

    return {
        "schema_version": 1,
        "cases_path": str(cases_path),
        "retriever_shared_with_production_shadow": True,
        "total_cases": len(cases),
        "by_stratum_counts": dict(stratum_counts),
        "metrics": {
            "baseline_funes": metrics_a,
            "anti_funes": metrics_b,
        },
        "paired_comparison": stats,
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Evaluador pareado-clusterizado LongMemEval-Penta (KU + ABS + MR)")
    p.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    p.add_argument("--abs-threshold", type=float, default=0.24)
    p.add_argument("--require-abs-stratum", action="store_true", help="Exit 1 si faltan casos negativos ABS")
    p.add_argument("--json", action="store_true", dest="json_output")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = evaluate(args.cases, abs_threshold=args.abs_threshold)
    if args.json_output:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        pc = report["paired_comparison"]
        print(
            f"cases={report['total_cases']} strata={report['by_stratum_counts']} "
            f"baseline={report['metrics']['baseline_funes']['overall']} "
            f"anti_funes={report['metrics']['anti_funes']['overall']} "
            f"diff={pc['mean_diff_b_minus_a']} CI95={pc['ci95_b_minus_a']}"
        )
    if args.require_abs_stratum and report["by_stratum_counts"].get("ABS", 0) < 1:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
