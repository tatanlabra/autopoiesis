#!/usr/bin/env python3
"""model_self_diagnosis.py — Autodiagnóstico estadístico 0-cuota de modelos y esfuerzo.

Evalúa telemetría operativa real (`event_type` en {"runtime", "record"}) en
`penta-agent/memory/model-performance.jsonl` excluyendo:
  - eventos `discover` / `fallback`
  - filas sintéticas (`telemetry_provenance.is_operational_model_event`)
  - filas `status == "skipped"` (contabilizadas aparte, nunca en el denominador)

Calcula:
  1. Por brazo `(provider:model:effort:role)`: tasa de confiabilidad operativa
     (`status == "success"`), IC 95% de Wilson (con nota de cautela si hay
     correlación intra-clúster), latencia/costo medios y media de `quality_score`
     cuando exista evaluación explícita.
  2. Abstención explícita (`INSUFFICIENT_SAMPLE` / `INSUFFICIENT_CLUSTERS`) si
     `n < min_samples` o `n_clusters < min_clusters`.
  3. Comparación pareada y clusterizada de Miller (2024) entre dos brazos `A` y `B`:
       d_i = s_{B,i} - s_{A,i},  d_bar = mean(d_i)
       SE_cluster = (1/n) * sqrt(sum_c (sum_{i in c} (d_i - d_bar))^2)
     junto con MDE (alpha=0.05, power=0.80) y regla de no inferioridad FrugalGPT:
     recomienda adoptar `B` solo si `n_pairs >= min_samples`,
     `n_clusters >= min_clusters`, `ci95_low >= -equivalence_margin` y `B`
     demuestra menor costo o latencia medidos que `A`.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from telemetry_provenance import is_operational_model_event  # noqa: E402

DEFAULT_PERFORMANCE_LOG = ROOT / "memory" / "model-performance.jsonl"
RUNTIME_EVENT_TYPES = frozenset({"runtime", "record"})
Z_95 = 1.959963984540054
Z_80 = 0.8416212335729143


def wilson_ci95(successes: int, total: int, z: float = Z_95) -> tuple[float, float]:
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)
    return (max(0.0, center - half), min(1.0, center + half))


def miller_paired_clustered_stats(
    pairs: list[tuple[str, float, float]],
    z: float = Z_95,
) -> dict[str, Any]:
    """Compute paired-clustered mean difference (B - A), SE, CI95 and MDE.

    Each tuple is (cluster_id, score_a, score_b).
    """
    n = len(pairs)
    if n == 0:
        return {
            "n_pairs": 0,
            "n_clusters": 0,
            "mean_a": None,
            "mean_b": None,
            "mean_diff_b_minus_a": None,
            "se_paired_clustered": None,
            "ci95_b_minus_a": None,
            "mde_80pct": None,
        }
    scores_a = [a for _, a, _ in pairs]
    scores_b = [b for _, _, b in pairs]
    diffs = [b - a for _, a, b in pairs]
    d_bar = sum(diffs) / n

    by_cluster: dict[str, float] = defaultdict(float)
    for (cluster_id, _, _), d_i in zip(pairs, diffs):
        by_cluster[cluster_id] += d_i - d_bar

    se_cluster = math.sqrt(sum(val * val for val in by_cluster.values())) / n
    ci_low = d_bar - z * se_cluster
    ci_high = d_bar + z * se_cluster
    mde = (Z_95 + Z_80) * se_cluster
    return {
        "n_pairs": n,
        "n_clusters": len(by_cluster),
        "mean_a": round(sum(scores_a) / n, 6),
        "mean_b": round(sum(scores_b) / n, 6),
        "mean_diff_b_minus_a": round(d_bar, 6),
        "se_paired_clustered": round(se_cluster, 6),
        "ci95_b_minus_a": [round(ci_low, 6), round(ci_high, 6)],
        "mde_80pct": round(mde, 6),
    }


def _arm_key(row: dict[str, Any]) -> str:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    provider = str(row.get("provider") or "unknown").strip()
    model = str(row.get("model") or "__default__").strip()
    effort = str(meta.get("effort") or "default").strip()
    role = str(row.get("role") or "general").strip()
    return f"{provider}:{model}:{effort}:{role}"


def _cluster_id(row: dict[str, Any], idx: int) -> str:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    cid = meta.get("cluster_id") or meta.get("session_id") or meta.get("conversation_id")
    if isinstance(cid, str) and cid.strip():
        return cid.strip()
    task_id = str(row.get("task_id") or "").strip()
    if task_id:
        return task_id.split(":", 1)[0]
    return f"row-{idx}"


def _pair_id(row: dict[str, Any]) -> str | None:
    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    pid = meta.get("pair_id") or row.get("task_id")
    if isinstance(pid, str) and pid.strip():
        return pid.strip()
    return None


def _metric_value(row: dict[str, Any], metric: str) -> float | None:
    if metric == "reliability":
        return 1.0 if str(row.get("status") or "").strip().lower() == "success" else 0.0
    if metric == "quality_score":
        val = row.get("quality_score")
        if val is None and isinstance(row.get("metadata"), dict):
            val = row["metadata"].get("quality_score")
        if isinstance(val, (int, float)) and math.isfinite(float(val)):
            return float(val)
        return None
    return None


def load_operational_rows(log_path: Path) -> tuple[list[dict[str, Any]], dict[str, int]]:
    counters = {
        "total_lines": 0,
        "malformed": 0,
        "ignored_non_runtime": 0,
        "ignored_synthetic": 0,
        "skipped": 0,
        "operational_runtime": 0,
    }
    accepted: list[dict[str, Any]] = []
    if not log_path.is_file():
        return accepted, counters

    for raw_line in log_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        counters["total_lines"] += 1
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            counters["malformed"] += 1
            continue
        if not isinstance(row, dict):
            counters["malformed"] += 1
            continue
        if not is_operational_model_event(row):
            counters["ignored_synthetic"] += 1
            continue
        ev_type = str(row.get("event_type") or "").strip().lower()
        if ev_type not in RUNTIME_EVENT_TYPES:
            counters["ignored_non_runtime"] += 1
            continue
        status = str(row.get("status") or "").strip().lower()
        if status == "skipped":
            counters["skipped"] += 1
            continue
        counters["operational_runtime"] += 1
        accepted.append(row)
    return accepted, counters


def diagnose(
    log_path: Path,
    *,
    min_samples: int = 10,
    min_clusters: int = 3,
    equivalence_margin: float = 0.05,
    compare: tuple[str, str] | None = None,
    metric: str = "reliability",
) -> dict[str, Any]:
    rows, counters = load_operational_rows(log_path)
    grouped: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    for idx, row in enumerate(rows):
        grouped[_arm_key(row)].append((idx, row))

    arms: list[dict[str, Any]] = []
    sufficient_arms = 0
    for arm_id in sorted(grouped):
        entries = grouped[arm_id]
        n = len(entries)
        successes = sum(1 for _, r in entries if str(r.get("status") or "").lower() == "success")
        degraded = sum(1 for _, r in entries if str(r.get("status") or "").lower() == "degraded")
        failures = n - successes - degraded
        clusters = {_cluster_id(r, idx) for idx, r in entries}
        n_clusters = len(clusters)
        latencies = [float(r["latency_ms"]) for _, r in entries if isinstance(r.get("latency_ms"), (int, float))]
        costs = [float(r["cost_usd"]) for _, r in entries if isinstance(r.get("cost_usd"), (int, float))]
        qualities = [q for _, r in entries if (q := _metric_value(r, "quality_score")) is not None]

        ci_low, ci_high = wilson_ci95(successes, n)
        if n < min_samples:
            arm_status = "INSUFFICIENT_SAMPLE"
        elif n_clusters < min_clusters:
            arm_status = "INSUFFICIENT_CLUSTERS"
        else:
            arm_status = "SUFFICIENT"
            sufficient_arms += 1

        arms.append({
            "arm": arm_id,
            "n": n,
            "n_clusters": n_clusters,
            "successes": successes,
            "degraded": degraded,
            "failures": failures,
            "success_rate": round(successes / n, 6) if n else 0.0,
            "wilson_ci95": [round(ci_low, 6), round(ci_high, 6)],
            "wilson_independence_note": (
                "multiple_obs_per_cluster_prefer_paired_clustered" if n > n_clusters else "independent_clusters"
            ),
            "mean_latency_ms": round(statistics.fmean(latencies), 2) if latencies else None,
            "mean_cost_usd": round(statistics.fmean(costs), 6) if costs else None,
            "quality_n": len(qualities),
            "mean_quality_score": round(statistics.fmean(qualities), 6) if qualities else None,
            "status": arm_status,
        })

    comparison: dict[str, Any] | None = None
    if compare is not None:
        arm_a, arm_b = compare
        by_pair_a: dict[str, tuple[str, float, dict[str, Any]]] = {}
        by_pair_b: dict[str, tuple[str, float, dict[str, Any]]] = {}
        for idx, row in grouped.get(arm_a, []):
            pid = _pair_id(row)
            val = _metric_value(row, metric)
            if pid and val is not None:
                by_pair_a[pid] = (_cluster_id(row, idx), val, row)
        for idx, row in grouped.get(arm_b, []):
            pid = _pair_id(row)
            val = _metric_value(row, metric)
            if pid and val is not None:
                by_pair_b[pid] = (_cluster_id(row, idx), val, row)

        shared_pids = sorted(set(by_pair_a) & set(by_pair_b))
        pairs = [(by_pair_a[pid][0], by_pair_a[pid][1], by_pair_b[pid][1]) for pid in shared_pids]
        stats = miller_paired_clustered_stats(pairs)

        costs_a = [float(by_pair_a[pid][2]["cost_usd"]) for pid in shared_pids if isinstance(by_pair_a[pid][2].get("cost_usd"), (int, float))]
        costs_b = [float(by_pair_b[pid][2]["cost_usd"]) for pid in shared_pids if isinstance(by_pair_b[pid][2].get("cost_usd"), (int, float))]
        lat_a = [float(by_pair_a[pid][2]["latency_ms"]) for pid in shared_pids if isinstance(by_pair_a[pid][2].get("latency_ms"), (int, float))]
        lat_b = [float(by_pair_b[pid][2]["latency_ms"]) for pid in shared_pids if isinstance(by_pair_b[pid][2].get("latency_ms"), (int, float))]

        mean_cost_a = statistics.fmean(costs_a) if costs_a else None
        mean_cost_b = statistics.fmean(costs_b) if costs_b else None
        mean_lat_a = statistics.fmean(lat_a) if lat_a else None
        mean_lat_b = statistics.fmean(lat_b) if lat_b else None

        cheaper_or_faster = (
            (mean_cost_a is not None and mean_cost_b is not None and mean_cost_b < mean_cost_a)
            or (mean_lat_a is not None and mean_lat_b is not None and mean_lat_b < mean_lat_a)
        )

        if stats["n_pairs"] < min_samples:
            rec = "INSUFFICIENT_PAIRED_SAMPLE"
        elif stats["n_clusters"] < min_clusters:
            rec = "INSUFFICIENT_CLUSTERS"
        else:
            ci_low, ci_high = stats["ci95_b_minus_a"]
            if ci_low >= -equivalence_margin and cheaper_or_faster:
                rec = "ADOPT_B_NON_INFERIOR_CHEAPER"
            elif ci_high < -equivalence_margin:
                rec = "KEEP_A_SUPERIOR"
            else:
                rec = "INCONCLUSIVE_WIDE_CI"

        comparison = {
            "arm_a": arm_a,
            "arm_b": arm_b,
            "metric": metric,
            "equivalence_margin": equivalence_margin,
            **stats,
            "mean_cost_a": round(mean_cost_a, 6) if mean_cost_a is not None else None,
            "mean_cost_b": round(mean_cost_b, 6) if mean_cost_b is not None else None,
            "mean_latency_a_ms": round(mean_lat_a, 2) if mean_lat_a is not None else None,
            "mean_latency_b_ms": round(mean_lat_b, 2) if mean_lat_b is not None else None,
            "frugal_recommendation": rec,
        }

    overall_sufficient = sufficient_arms > 0
    if comparison is not None:
        overall_sufficient = overall_sufficient and (
            comparison["n_pairs"] >= min_samples and comparison["n_clusters"] >= min_clusters
        )
    overall_status = "SUFFICIENT" if overall_sufficient else "INSUFFICIENT_SAMPLE"

    return {
        "schema_version": 1,
        "performance_log": str(log_path),
        "min_samples": min_samples,
        "min_clusters": min_clusters,
        "equivalence_margin": equivalence_margin,
        "overall_status": overall_status,
        "filtered_rows": counters,
        "arms": arms,
        "comparison": comparison,
    }


def record_performance_row(
    log_path: Path,
    *,
    arm: str,
    outcome: str,
    cluster_id: str,
    evidence_ref: str,
    role: str = "general",
    pair_id: str = "",
    task_id: str = "",
    provider: str = "",
    model: str = "",
    effort: str = "default",
    latency_ms: float | None = None,
    quality_score: float | None = None,
    cost_usd: float | None = None,
) -> dict[str, Any]:
    """Append one canonical operational runtime row matching diagnose() schema (0600, append-only)."""
    from datetime import UTC, datetime

    norm_outcome = outcome.strip().lower()
    if norm_outcome not in {"success", "ok", "fail", "error", "timeout", "partial"}:
        raise ValueError(f"Unsupported outcome: {outcome}")
    clean_ref = str(evidence_ref or "").strip()
    import re as _re  # noqa: PLC0415

    _valid_ev = bool(
        _re.match(r"^(?:cmd:.+#0|test:.+#(?:0|pass|passed|ok|100%|\d+passed|\d+/\d+)|gate:[A-Za-z0-9_./:@=-]+#(?:0|pass|passed|ok|0rojo)|file:[^\s@#]+(?:@[A-Za-z0-9:_-]+|#L\d+(?:-L\d+)?)?|receipt:[^\s]+|commit:[0-9a-fA-F]{7,40}|human:.+)$", clean_ref, _re.IGNORECASE)
    )
    if not _valid_ev:
        raise ValueError(
            "evidence_ref must match structured passing grammar (cmd:<cmd>#0, test:<suite>#PASS|N/N, gate:<id>#0, file:<path>, commit:<sha>, human:<ref>)"
        )
    ok_flag = norm_outcome in {"success", "ok"}
    canon_status = "success" if ok_flag else ("degraded" if norm_outcome == "partial" else "failure")
    parts = [p.strip() for p in arm.split(":") if p.strip()]
    eff_provider = provider or (parts[0] if len(parts) >= 1 else "custom")
    eff_model = model or (parts[1] if len(parts) >= 2 else arm.strip())
    eff_effort = effort if effort != "default" else (parts[2] if len(parts) >= 3 else "default")
    eff_role = role if role != "general" else (parts[3] if len(parts) >= 4 else "general")
    eff_cluster = cluster_id.strip() or "default-cluster"
    eff_task = task_id.strip() or eff_cluster
    eff_pair = pair_id.strip() or eff_task

    row: dict[str, Any] = {
        "schema_version": 1,
        "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "event_type": "runtime",
        "source_mode": "operational_runtime",
        "synthetic": False,
        "provider": eff_provider,
        "model": eff_model,
        "role": eff_role,
        "status": canon_status,
        "task_id": eff_task,
        "metadata": {
            "effort": eff_effort,
            "cluster_id": eff_cluster,
            "pair_id": eff_pair,
            "model_verified": True,
            "evidence_ref": clean_ref,
            "raw_outcome": norm_outcome,
        },
    }
    if latency_ms is not None:
        row["latency_ms"] = round(float(latency_ms), 2)
    if quality_score is not None:
        row["quality_score"] = round(float(quality_score), 4)
    if cost_usd is not None:
        row["cost_usd"] = round(float(cost_usd), 6)

    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    try:
        os.chmod(log_path, 0o600)
    except OSError:
        pass
    return row


def _run_record_cli(argv: list[str]) -> int:
    rp = argparse.ArgumentParser(
        prog="model_self_diagnosis.py record",
        description="Append an operational runtime observation to model-performance.jsonl",
    )
    rp.add_argument("--performance-log", type=Path, default=DEFAULT_PERFORMANCE_LOG)
    rp.add_argument("--arm", required=True, help="Arm identifier (provider:model:effort:role)")
    rp.add_argument("--outcome", required=True, choices=["success", "ok", "fail", "error", "timeout", "partial"])
    rp.add_argument("--cluster", required=True, help="Task/session cluster ID for Miller clustered SE")
    rp.add_argument(
        "--evidence-ref",
        required=True,
        help="Structured verification evidence reference (e.g. test:pytest#0, gate:ci#PASS, human:review-1)",
    )
    rp.add_argument("--role", default="general")
    rp.add_argument("--pair-id", default="")
    rp.add_argument("--task-id", default="")
    rp.add_argument("--provider", default="")
    rp.add_argument("--model", default="")
    rp.add_argument("--effort", default="default")
    rp.add_argument("--latency-ms", type=float, default=None)
    rp.add_argument("--quality-score", type=float, default=None)
    rp.add_argument("--cost-usd", type=float, default=None)
    rp.add_argument("--json", action="store_true", dest="json_output")
    args = rp.parse_args(argv)
    row = record_performance_row(
        args.performance_log,
        arm=args.arm,
        outcome=args.outcome,
        cluster_id=args.cluster,
        evidence_ref=args.evidence_ref,
        role=args.role,
        pair_id=args.pair_id,
        task_id=args.task_id,
        provider=args.provider,
        model=args.model,
        effort=args.effort,
        latency_ms=args.latency_ms,
        quality_score=args.quality_score,
        cost_usd=args.cost_usd,
    )
    if args.json_output:
        print(json.dumps(row, ensure_ascii=False, indent=2))
    else:
        print(f"recorded arm={_arm_key(row)} status={row['status']} cluster={row['metadata']['cluster_id']} -> {args.performance_log}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Autodiagnóstico estadístico 0-cuota de modelos y esfuerzo (penta-agent v3.3)"
    )
    parser.add_argument("--performance-log", type=Path, default=DEFAULT_PERFORMANCE_LOG)
    parser.add_argument("--min-samples", type=int, default=10)
    parser.add_argument("--min-clusters", type=int, default=3)
    parser.add_argument("--equivalence-margin", type=float, default=0.05)
    parser.add_argument("--compare", nargs=2, metavar=("ARM_A", "ARM_B"))
    parser.add_argument("--metric", choices=["reliability", "quality_score"], default="reliability")
    parser.add_argument("--output", type=Path, default=None, help="Escribe el reporte JSON de forma atómica en esta ruta")
    parser.add_argument("--require-sufficient", action="store_true", help="Exit 1 si overall_status != SUFFICIENT")
    parser.add_argument("--json", action="store_true", dest="json_output")
    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "record":
        return _run_record_cli(raw_argv[1:])
    parser = build_parser()
    args = parser.parse_args(raw_argv)
    report = diagnose(
        args.performance_log,
        min_samples=max(1, args.min_samples),
        min_clusters=max(1, args.min_clusters),
        equivalence_margin=max(0.0, args.equivalence_margin),
        compare=tuple(args.compare) if args.compare else None,
        metric=args.metric,
    )
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(args.output.parent),
            prefix=f".{args.output.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, args.output)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    if args.json_output:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        fr = report["filtered_rows"]
        print(
            f"overall={report['overall_status']} runtime={fr['operational_runtime']} "
            f"skipped={fr['skipped']} ignored_non_runtime={fr['ignored_non_runtime']} "
            f"ignored_synthetic={fr['ignored_synthetic']} arms={len(report['arms'])}"
        )
        for arm in report["arms"]:
            print(
                f"  - {arm['arm']}: {arm['successes']}/{arm['n']} ({arm['success_rate']:.3f}, "
                f"Wilson95={arm['wilson_ci95']}, clusters={arm['n_clusters']}, status={arm['status']})"
            )
        if report["comparison"]:
            c = report["comparison"]
            print(
                f"  compare({c['metric']}): {c['arm_b']} - {c['arm_a']} = {c['mean_diff_b_minus_a']} "
                f"SE_cluster={c['se_paired_clustered']} CI95={c['ci95_b_minus_a']} -> {c['frugal_recommendation']}"
            )
    if args.require_sufficient and report["overall_status"] != "SUFFICIENT":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
