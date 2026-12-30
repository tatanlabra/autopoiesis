"""Tests falsados para model_self_diagnosis.py y cableado runtime (E3.2 / C2).

Todas las expectativas estadísticas están derivadas a mano:
- Wilson 95% (z=1.959963984540054) para k=8, n=10:
    p=0.8, z^2=3.84145882, denom=1+z^2/10=1.384145882
    center=(0.8 + 0.192072941)/1.384145882 = 0.71674016
    half=(1.959964/1.384145882)*sqrt((0.16 + 0.09603647)/10) = 0.22659781
    => [0.490142, 0.943338]
- Miller (2024) SE pareado-clusterizado lineal:
    SE_cluster = (1/n) * sqrt(sum_c (sum_{i in c} (d_i - d_bar))^2)
    Ejemplo con 4 pares en 2 clústeres:
      c1: d = [0.2, 0.2], c2: d = [-0.2, -0.2] -> d_bar = 0.0
      sum_c1 = 0.4 -> 0.16; sum_c2 = -0.4 -> 0.16 -> sqrt(0.32)/4 = 0.141421356
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DIAG_SCRIPT = ROOT / "scripts" / "model_self_diagnosis.py"
ROUTER_SCRIPT = ROOT / "scripts" / "model_router.py"


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return path


def _run_diag(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(DIAG_SCRIPT), *args],
        text=True,
        capture_output=True,
        check=False,
    )


def _runtime_row(
    *,
    provider: str = "gemini",
    model: str = "gemini-4-carbon-medium",
    effort: str = "medium",
    role: str = "review",
    status: str = "success",
    latency_ms: int = 1000,
    cost_usd: float = 0.02,
    quality_score: float | None = None,
    task_id: str = "t-1",
    cluster_id: str = "c-1",
    pair_id: str | None = None,
    event_type: str = "runtime",
    extra_meta: dict | None = None,
) -> dict:
    meta = {
        "effort": effort,
        "cluster_id": cluster_id,
        "transport": "agy-bridge",
        "model_verified": True,
    }
    if pair_id is not None:
        meta["pair_id"] = pair_id
    if extra_meta:
        meta.update(extra_meta)
    row = {
        "timestamp": "2026-12-29T12:00:00Z",
        "policy_version": "v3_penta",
        "event_type": event_type,
        "provider": provider,
        "model": model,
        "role": role,
        "skill": "agy-bridge",
        "status": status,
        "latency_ms": latency_ms,
        "cost_usd": cost_usd,
        "task_id": task_id,
        "metadata": meta,
    }
    if quality_score is not None:
        row["quality_score"] = quality_score
    return row


def test_wilson_95_filters_discover_synthetic_and_excludes_skipped_from_denominator(tmp_path: Path) -> None:
    """Falla 10/10: excluir discover, sintéticas y skipped del denominador; Wilson 95% exacto para 8/10."""
    rows = [
        _runtime_row(status="success", task_id=f"ok-{i}", cluster_id=f"c-{i % 4}")
        for i in range(8)
    ] + [
        _runtime_row(status="failure", task_id=f"fail-{i}", cluster_id=f"c-{i % 4}")
        for i in range(2)
    ] + [
        # Debe contarse aparte en skipped_count, NO inflar n=10
        _runtime_row(status="skipped", task_id="skip-1", cluster_id="c-0"),
        # Debe filtrarse por event_type=discover
        _runtime_row(status="success", task_id="disc-1", event_type="discover"),
        # Debe filtrarse por procedencia sintética
        _runtime_row(status="success", task_id="syn-1", extra_meta={"source": "eval_harness"}),
    ]
    log = _write_jsonl(tmp_path / "perf.jsonl", rows)
    proc = _run_diag("--performance-log", str(log), "--min-samples", "10", "--min-clusters", "3", "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    assert data["filtered_rows"]["operational_runtime"] == 10
    assert data["filtered_rows"]["skipped"] == 1
    assert data["filtered_rows"]["ignored_non_runtime"] == 1
    assert data["filtered_rows"]["ignored_synthetic"] == 1
    assert len(data["arms"]) == 1
    arm = data["arms"][0]
    assert arm["n"] == 10
    assert arm["successes"] == 8
    assert arm["n_clusters"] == 4
    assert arm["status"] == "SUFFICIENT"
    assert math.isclose(arm["success_rate"], 0.8, abs_tol=1e-6)
    assert math.isclose(arm["wilson_ci95"][0], 0.490142, abs_tol=1e-4)
    assert math.isclose(arm["wilson_ci95"][1], 0.943338, abs_tol=1e-4)


def test_abstains_when_samples_or_independent_clusters_insufficient(tmp_path: Path) -> None:
    """Falla 10/10: 10 filas dentro de 1 sola conversación/clúster deben abstenerse (INSUFFICIENT_CLUSTERS)."""
    single_cluster_rows = [
        _runtime_row(task_id=f"t-{i}", cluster_id="same-conv")
        for i in range(12)
    ]
    log = _write_jsonl(tmp_path / "one_cluster.jsonl", single_cluster_rows)
    proc = _run_diag(
        "--performance-log", str(log),
        "--min-samples", "10", "--min-clusters", "3",
        "--require-sufficient", "--json",
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    assert data["overall_status"] == "INSUFFICIENT_SAMPLE"
    assert data["arms"][0]["status"] == "INSUFFICIENT_CLUSTERS"


def test_miller_2024_paired_clustered_se_and_frugalgpt_non_inferiority(tmp_path: Path) -> None:
    """Falla 10/10: fórmula lineal SE_cluster exacta y regla FrugalGPT (equivalencia + menor costo/latencia)."""
    # 4 tareas pareadas en 2 clústeres para verificar fórmula exacta de SE_cluster:
    # c1: d = [+0.2, +0.2], c2: d = [-0.2, -0.2] => d_bar = 0.0, SE_cluster = sqrt(0.32)/4 = 0.141421356
    rows = []
    diffs_by_cluster = [("c1", "p1", 0.9, 0.7), ("c1", "p2", 0.8, 0.6), ("c2", "p3", 0.6, 0.8), ("c2", "p4", 0.5, 0.7)]
    for cid, pid, q_cheap, q_heavy in diffs_by_cluster:
        rows.append(_runtime_row(model="heavy", effort="high", cost_usd=0.08, latency_ms=4000, quality_score=q_heavy, task_id=pid, pair_id=pid, cluster_id=cid))
        rows.append(_runtime_row(model="cheap", effort="medium", cost_usd=0.02, latency_ms=1200, quality_score=q_cheap, task_id=pid, pair_id=pid, cluster_id=cid))

    log = _write_jsonl(tmp_path / "paired4.jsonl", rows)
    proc = _run_diag(
        "--performance-log", str(log),
        "--compare", "gemini:heavy:high:review", "gemini:cheap:medium:review",
        "--metric", "quality_score",
        "--min-samples", "4", "--min-clusters", "2",
        "--equivalence-margin", "0.05",
        "--json",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    comp = data["comparison"]
    assert comp["n_pairs"] == 4
    assert comp["n_clusters"] == 2
    assert math.isclose(comp["mean_diff_b_minus_a"], 0.0, abs_tol=1e-6)
    expected_se = math.sqrt(0.32) / 4.0
    assert math.isclose(comp["se_paired_clustered"], expected_se, abs_tol=1e-6)
    # IC95% = [-0.277, +0.277] -> cruza -0.05 -> NO puede declarar equivalencia FrugalGPT
    assert comp["frugal_recommendation"] == "INCONCLUSIVE_WIDE_CI"


def test_frugalgpt_recommends_cheaper_tier_only_when_ci_lower_exceeds_minus_margin(tmp_path: Path) -> None:
    """Falla 9/10: recomendar tier barato cuando n>=10, clusters>=3, CI_low >= -0.05 y menor costo."""
    fixture = ROOT / "contracts" / "fixtures" / "v33_model_perf_sufficient.jsonl"
    proc = _run_diag(
        "--performance-log", str(fixture),
        "--compare", "gemini:gemini-4-neon-high:high:review", "gemini:gemini-4-carbon-medium:medium:review",
        "--metric", "quality_score",
        "--min-samples", "10", "--min-clusters", "3",
        "--equivalence-margin", "0.05",
        "--require-sufficient", "--json",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    comp = data["comparison"]
    assert comp["n_pairs"] == 10
    assert comp["n_clusters"] == 5
    assert comp["ci95_b_minus_a"][0] >= -0.05
    assert comp["frugal_recommendation"] == "ADOPT_B_NON_INFERIOR_CHEAPER"


def test_paired_comparison_abstains_without_shared_tasks(tmp_path: Path) -> None:
    """Falla 9/10: 10 filas repartidas sin pair_id/task_id compartido -> abstención pareada."""
    rows = [
        _runtime_row(model="heavy", effort="high", task_id=f"h-{i}", pair_id=f"h-{i}", cluster_id=f"c-{i % 4}")
        for i in range(10)
    ] + [
        _runtime_row(model="cheap", effort="medium", task_id=f"l-{i}", pair_id=f"l-{i}", cluster_id=f"c-{i % 4}")
        for i in range(10)
    ]
    log = _write_jsonl(tmp_path / "unpaired.jsonl", rows)
    proc = _run_diag(
        "--performance-log", str(log),
        "--compare", "gemini:heavy:high:review", "gemini:cheap:medium:review",
        "--min-samples", "5", "--min-clusters", "3", "--json",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    comp = json.loads(proc.stdout)["comparison"]
    assert comp["n_pairs"] == 0
    assert comp["frugal_recommendation"] == "INSUFFICIENT_PAIRED_SAMPLE"


@pytest.mark.skipif(not ROUTER_SCRIPT.is_file(), reason="Requiere model_router.py del workspace completo")
def test_cmd_record_respects_disable_env_and_isolated_rank_reaches_accepted_ge_1(tmp_path: Path) -> None:
    """Falla 10/10: PENTA_AGENT_DISABLE_PERFORMANCE_WRITE=1 bloquea escritura en cmd_record y runtime alimenta rank."""
    perf_log = tmp_path / "model-performance.jsonl"
    rankings = tmp_path / "model-rankings.yaml"
    cache = tmp_path / "model-discovery-cache.json"
    override = tmp_path / "override.yaml"
    override.write_text(
        json.dumps(
            {
                "paths": {
                    "performance_log": str(perf_log),
                    "rankings": str(rankings),
                    "discovery_cache": str(cache),
                }
            }
        ),
        encoding="utf-8",
    )

    # 1) Con PENTA_AGENT_DISABLE_PERFORMANCE_WRITE=1 NO debe crear ni escribir el log
    env_disabled = os.environ.copy()
    env_disabled["PENTA_AGENT_DISABLE_PERFORMANCE_WRITE"] = "1"
    rec_disabled = subprocess.run(
        [
            sys.executable, str(ROUTER_SCRIPT),
            "--model-routing-override", str(override),
            "record",
            "--provider", "gemini",
            "--model", "gemini-4-carbon-medium",
            "--role", "review",
            "--skill", "agy-bridge",
            "--status", "success",
            "--event-type", "runtime",
            "--latency-ms", "950",
            "--json",
        ],
        text=True, capture_output=True, env=env_disabled, check=False,
    )
    assert rec_disabled.returncode == 0, rec_disabled.stderr + rec_disabled.stdout
    assert not perf_log.exists(), "cmd_record escribió pese a PENTA_AGENT_DISABLE_PERFORMANCE_WRITE=1"

    # 2) Sin la variable, escribe evento runtime y model_router rank pasa de accepted=0 a accepted>=1
    env_enabled = os.environ.copy()
    env_enabled.pop("PENTA_AGENT_DISABLE_PERFORMANCE_WRITE", None)
    rec_ok = subprocess.run(
        [
            sys.executable, str(ROUTER_SCRIPT),
            "--model-routing-override", str(override),
            "record",
            "--provider", "gemini",
            "--model", "gemini-4-carbon-medium",
            "--role", "review",
            "--skill", "agy-bridge",
            "--status", "success",
            "--event-type", "runtime",
            "--latency-ms", "950",
            "--metadata", json.dumps({"effort": "medium", "transport": "agy-bridge", "model_verified": True}),
            "--json",
        ],
        text=True, capture_output=True, env=env_enabled, check=False,
    )
    assert rec_ok.returncode == 0, rec_ok.stderr + rec_ok.stdout
    assert perf_log.exists()

    rank_proc = subprocess.run(
        [
            sys.executable, str(ROUTER_SCRIPT),
            "--model-routing-override", str(override),
            "rank", "--json",
        ],
        text=True, capture_output=True, env=env_enabled, check=False,
    )
    assert rank_proc.returncode == 0, rank_proc.stderr + rank_proc.stdout
    rank_data = json.loads(rank_proc.stdout)
    assert rank_data["source_rows"]["accepted"] >= 1
