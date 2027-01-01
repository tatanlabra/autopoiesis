#!/usr/bin/env python3
"""Longitudinal evaluation of active migrations, 95% CIs, and quota pressure.

Every migration/optimization in Penta Agent is treated as an ongoing hypothesis
declared in `specs/migrations-watch.json`. Measurements are appended to
`memory/longitudinal-benchmarks.jsonl` so autopoiesis stays empirically auditable
over time instead of degrading silently after a one-off benchmark.
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WATCH_SPEC_DEFAULT = ROOT / "specs" / "migrations-watch.json"
LEDGER_DEFAULT = ROOT / "memory" / "longitudinal-benchmarks.jsonl"
DEFAULT_QUOTA_MAX_AGE_S = int(os.environ.get("PENTA_QUOTA_MAX_AGE", "900") or 900)

STATES_ORDER = {
    "rollback_candidate": 5,
    "degraded_investigate": 4,
    "review_due": 3,
    "watch_ci_crosses_threshold": 2,
    "inconclusive_host_load": 1,
    "healthy": 0,
}


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _is_finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _is_nonneg_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _is_valid_ci(val: Any) -> bool:
    return (
        isinstance(val, list)
        and len(val) == 2
        and _is_finite_num(val[0])
        and _is_finite_num(val[1])
        and float(val[0]) <= float(val[1])
    )


def read_quota_snapshot(
    quota_cache_path: Path | None = None,
    *,
    now: datetime | None = None,
    max_age_seconds: int = DEFAULT_QUOTA_MAX_AGE_S,
) -> dict[str, Any]:
    """Read local cached quota status directly (0 tokens, 0 subprocesses, freshness-checked)."""
    now_dt = now or datetime.now(UTC)
    cache_path = quota_cache_path or Path(
        os.environ.get("PENTA_QUOTA_STATUS_JSON", str(Path.home() / ".cache" / "ai-quota-monitor" / "status.json"))
    )
    if not cache_path.is_file():
        return {"status": "unavailable", "available_providers": [], "pressured_providers": [], "exhausted_providers": [], "unknown_providers": []}
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "parse_error", "available_providers": [], "pressured_providers": [], "exhausted_providers": [], "unknown_providers": []}
    if not isinstance(payload, dict) or not isinstance(payload.get("providers"), list):
        return {"status": "schema_error", "available_providers": [], "pressured_providers": [], "exhausted_providers": [], "unknown_providers": []}

    gen_dt = _parse_iso(payload.get("generated_at") or payload.get("checked_at") or payload.get("updated_at"))
    if gen_dt is None:
        return {"status": "stale_or_undated", "available_providers": [], "pressured_providers": [], "exhausted_providers": [], "unknown_providers": []}
    age_s = (now_dt - gen_dt).total_seconds()
    if age_s < -60.0:
        return {
            "status": "future_clock_skew",
            "age_seconds": round(age_s, 1),
            "generated_at": payload.get("generated_at"),
            "available_providers": [],
            "pressured_providers": [],
            "exhausted_providers": [],
            "unknown_providers": [],
        }
    if age_s > max_age_seconds:
        return {
            "status": "stale",
            "age_seconds": round(age_s, 1),
            "generated_at": payload.get("generated_at"),
            "available_providers": [],
            "pressured_providers": [],
            "exhausted_providers": [],
            "unknown_providers": [],
        }

    available: list[str] = []
    pressured: list[str] = []
    exhausted: list[str] = []
    unknown: list[str] = []
    provider_summary: dict[str, Any] = {}
    for prov in payload["providers"]:
        if not isinstance(prov, dict):
            continue
        pid = str(prov.get("id") or "").strip()
        if not pid:
            continue
        status = str(prov.get("status") or "unknown")
        raw_windows = prov.get("windows") if isinstance(prov.get("windows"), list) else []
        official_quota_windows = [
            w for w in raw_windows
            if isinstance(w, dict)
            and w.get("metric_kind") == "quota"
            and str(w.get("confidence") or "") == "official"
            and _is_finite_num(w.get("percent"))
            and 0.0 <= float(w["percent"]) <= 1.0
            and not w.get("stale_since")
        ]
        max_pct = max((float(w["percent"]) for w in official_quota_windows), default=None)
        provider_summary[pid] = {
            "status": status,
            "official_quota_windows": len(official_quota_windows),
            "max_quota_pct": round(max_pct, 4) if max_pct is not None else None,
        }
        if status != "ok":
            pressured.append(pid)
        elif max_pct is None:
            # Provider without official quota window is NEVER treated as available quota capacity.
            unknown.append(pid)
        elif max_pct >= 0.99:
            exhausted.append(pid)
        elif max_pct >= 0.80:
            pressured.append(pid)
        else:
            available.append(pid)
    return {
        "status": "ok",
        "source": str(cache_path),
        "generated_at": payload.get("generated_at"),
        "age_seconds": round(max(0.0, age_s), 1),
        "available_providers": sorted(available),
        "pressured_providers": sorted(pressured),
        "exhausted_providers": sorted(exhausted),
        "unknown_providers": sorted(unknown),
        "providers": provider_summary,
        "warnings": list(payload.get("report_warnings") or payload.get("warnings") or []),
    }


def append_benchmark_record(
    report: dict[str, Any],
    *,
    ledger_path: Path = LEDGER_DEFAULT,
    quota_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append a normalized benchmark observation to the append-only longitudinal ledger."""
    record = {
        "schema_version": 1,
        "recorded_at": report.get("generated_at") or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "load_avg": report.get("load_avg"),
        "load_avg_before": report.get("load_avg_before"),
        "load_avg_after": report.get("load_avg_after"),
        "host_idle": bool(report.get("host_idle", False)),
        "capa1": report.get("capa1"),
        "capa3": report.get("capa3"),
        "gold_v5": report.get("gold_v5"),
        "rag_cache_ttl_test_passed": report.get("rag_cache_ttl_test_passed"),
        "loop_checks": report.get("loop_checks"),
        "closeout_governance": report.get("closeout_governance"),
        "model_performance": report.get("model_performance"),
        "memory_shadow": report.get("memory_shadow"),
        "quota": quota_snapshot if quota_snapshot is not None else read_quota_snapshot(),
    }
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def load_ledger_with_integrity(ledger_path: Path = LEDGER_DEFAULT) -> tuple[list[dict[str, Any]], int]:
    if not ledger_path.is_file():
        return [], 0
    rows: list[dict[str, Any]] = []
    corrupt = 0
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            corrupt += 1
            continue
        if isinstance(item, dict):
            rows.append(item)
        else:
            corrupt += 1
    return rows, corrupt


def load_ledger(ledger_path: Path = LEDGER_DEFAULT) -> list[dict[str, Any]]:
    rows, _ = load_ledger_with_integrity(ledger_path)
    return rows


def _latest_attempt(records: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
    for row in reversed(records):
        if key in row and row.get(key) is not None:
            return row
    return None


def _latest_valid(records: list[dict[str, Any]], key: str, *, idle_only: bool = False) -> dict[str, Any] | None:
    for row in reversed(records):
        val = row.get(key)
        if not isinstance(val, dict) or "error" in val:
            continue
        if idle_only and not row.get("host_idle"):
            continue
        return row
    return None


def _days_since(ts: str | None, now: datetime) -> float | None:
    dt = _parse_iso(ts)
    if dt is None:
        return None
    delta_s = (now - dt).total_seconds()
    if delta_s < -60.0:
        return None
    return round(max(0.0, delta_s) / 86400.0, 2)


def _check_gold_v5_status(records: list[dict[str, Any]], now: datetime, review_days: float) -> tuple[str, str, dict[str, Any]]:
    """Strict validator for latest gold_v5 record (completeness, freshness, zero failures)."""
    attempt = _latest_attempt(records, "gold_v5")
    if attempt is None:
        return ("review_due", "Falta evaluacion gold v5 en la serie longitudinal.", {})
    gv = attempt.get("gold_v5")
    if not isinstance(gv, dict) or "error" in gv:
        return ("degraded_investigate", f"Ultimo intento de gold v5 fallo o es invalido ({gv}).", {"recorded_at": attempt.get("recorded_at")})
    age = _days_since(attempt.get("recorded_at"), now)
    if age is None:
        return ("degraded_investigate", "Fecha invalida en evaluacion gold v5.", {})
    failed = gv.get("failed_cases")
    if not _is_nonneg_int(failed):
        return ("degraded_investigate", "Evaluacion gold v5 incompleta: falta failed_cases entero no negativo.", {"recorded_at": attempt.get("recorded_at")})
    if failed > 0:
        return ("rollback_candidate", f"Regresion en gold v5 ({failed} casos fallidos).", {"recorded_at": attempt.get("recorded_at"), "failed_cases": failed})
    req_metrics = ("recall_at_k", "mrr", "precision_at_k", "negative_abstention_rate")
    missing = [m for m in req_metrics if not _is_finite_num(gv.get(m)) or not (0.0 <= float(gv[m]) <= 1.0)]
    if missing:
        return ("degraded_investigate", f"Evaluacion gold v5 incompleta o fuera de rango [0,1]: {missing}.", {"recorded_at": attempt.get("recorded_at")})
    if float(gv["negative_abstention_rate"]) != 1.0:
        return ("rollback_candidate", f"Regresion en abstencion negativa gold v5 ({gv['negative_abstention_rate']}).", {"recorded_at": attempt.get("recorded_at")})
    if age > review_days:
        return ("review_due", f"Evaluacion gold v5 vencida ({age}d > {review_days}d).", {"recorded_at": attempt.get("recorded_at"), "age_days": age})
    return ("healthy", f"gold v5 valido (0 fallos, recall={gv['recall_at_k']}, mrr={gv['mrr']}, edad {age}d).", {"recorded_at": attempt.get("recorded_at"), "age_days": age, "failed_cases": 0})


def _eval_capa1(item: dict[str, Any], records: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    review_days = float(item.get("review_every_days", 14))
    thr = item.get("thresholds") or {}

    last_attempt = _latest_attempt(records, "capa1")
    if last_attempt is None:
        return {"state": "review_due", "reason": "Sin mediciones longitudinales de Capa 1 aun.", "evidence": {}}
    if _days_since(last_attempt.get("recorded_at"), now) is None:
        return {"state": "degraded_investigate", "reason": "Fecha invalida o futura en ultimo intento de Capa 1.", "evidence": {"recorded_at": last_attempt.get("recorded_at")}}
    if not isinstance(last_attempt.get("capa1"), dict) or "error" in last_attempt["capa1"]:
        return {
            "state": "degraded_investigate",
            "reason": f"Ultimo intento de Capa 1 fallo ({last_attempt.get('capa1')}).",
            "evidence": {"recorded_at": last_attempt.get("recorded_at")},
        }

    # Check latest TTL test and gold_v5 signals first
    ttl_row = _latest_attempt(records, "rag_cache_ttl_test_passed")
    if ttl_row is None:
        ttl_state, ttl_reason = "review_due", "Falta evidencia de ejecucion de la prueba TTL de cache RAG."
    elif ttl_row.get("rag_cache_ttl_test_passed") is False:
        return {
            "state": "rollback_candidate",
            "reason": "Fallo en prueba de revalidacion TTL de cache RAG.",
            "evidence": {"recorded_at": ttl_row.get("recorded_at")},
        }
    elif ttl_row.get("rag_cache_ttl_test_passed") is not True:
        ttl_state, ttl_reason = "degraded_investigate", "Campo rag_cache_ttl_test_passed no es booleano valido."
    else:
        ttl_age = _days_since(ttl_row.get("recorded_at"), now)
        if ttl_age is None or ttl_age > review_days:
            ttl_state, ttl_reason = "review_due", f"Prueba TTL de cache RAG vencida ({ttl_age}d > {review_days}d)."
        else:
            ttl_state, ttl_reason = "healthy", "Prueba TTL ok."

    gold_state, gold_reason, gold_ev = _check_gold_v5_status(records, now, review_days)
    if gold_state == "rollback_candidate":
        return {"state": "rollback_candidate", "reason": gold_reason, "evidence": gold_ev}

    latest_idle = _latest_valid(records, "capa1", idle_only=True)
    latest_any = latest_idle or last_attempt
    age_days = _days_since(latest_any.get("recorded_at"), now)
    if age_days is None:
        return {"state": "degraded_investigate", "reason": "Fecha invalida en registro de Capa 1.", "evidence": {}}

    c1 = latest_any["capa1"]
    summary = c1.get("summary") if isinstance(c1.get("summary"), dict) else {}
    rag_rows = summary.get("rag_context_rows_ms") if isinstance(summary.get("rag_context_rows_ms"), dict) else {}
    steady = c1.get("steady") if isinstance(c1.get("steady"), dict) else {}
    p50 = rag_rows.get("p50_ms")
    ci = rag_rows.get("p50_ci95_ms")
    steady_ms = steady.get("wall_ms")
    steady_ci = steady.get("wall_ci95_ms")

    evidence = {
        "recorded_at": latest_any.get("recorded_at"),
        "host_idle": bool(latest_any.get("host_idle")),
        "load_avg": latest_any.get("load_avg"),
        "age_days": age_days,
        "rag_rows_p50_ms": p50,
        "rag_rows_p50_ci95_ms": ci,
        "steady_wall_ms": steady_ms,
        "steady_wall_ci95_ms": steady_ci,
        "gold_v5_state": gold_state,
        "ttl_test_state": ttl_state,
    }
    if not (_is_finite_num(p50) and _is_valid_ci(ci) and _is_finite_num(steady_ms) and _is_valid_ci(steady_ci)):
        return {
            "state": "degraded_investigate",
            "reason": "Evidencia incompleta o no finita en Capa 1 (faltan p50/steady/IC 95%).",
            "evidence": evidence,
        }
    if age_days > review_days:
        return {"state": "review_due", "reason": f"Medicion Capa 1 vencida ({age_days}d > {review_days}d).", "evidence": evidence}
    if not latest_any.get("host_idle"):
        return {"state": "inconclusive_host_load", "reason": "Ultima medicion Capa 1 fue bajo carga del host (host_idle=false).", "evidence": evidence}

    max_p50 = float(thr.get("max_rag_rows_p50_ms", 10.0))
    max_ci_hi = float(thr.get("max_rag_rows_ci95_high_ms", 15.0))
    max_steady = float(thr.get("max_steady_wall_idle_ms", 100.0))
    if float(p50) > max_ci_hi:
        return {"state": "rollback_candidate", "reason": f"rag_rows p50={p50} ms supera techo {max_ci_hi} ms en reposo.", "evidence": evidence}
    if float(p50) > max_p50 or float(steady_ms) > max_steady:
        return {"state": "degraded_investigate", "reason": f"Latencia Capa 1 fuera de umbral en reposo (rag_rows p50={p50} ms, steady={steady_ms} ms).", "evidence": evidence}
    if float(ci[1]) > max_ci_hi:
        return {"state": "watch_ci_crosses_threshold", "reason": f"IC 95% superior de rag_rows ({ci[1]} ms) cruza {max_ci_hi} ms.", "evidence": evidence}
    if gold_state != "healthy":
        return {"state": gold_state, "reason": gold_reason, "evidence": evidence}
    if ttl_state != "healthy":
        return {"state": ttl_state, "reason": ttl_reason, "evidence": evidence}
    return {"state": "healthy", "reason": f"Capa 1 sana en reposo (rag_rows p50={p50} ms, IC 95% {ci}, steady={steady_ms} ms, gold v5 0 fallos, TTL ok).", "evidence": evidence}


def _eval_capa3(item: dict[str, Any], records: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    review_days = float(item.get("review_every_days", 14))
    thr = item.get("thresholds") or {}

    last_attempt = _latest_attempt(records, "capa3")
    if last_attempt is None:
        return {"state": "review_due", "reason": "Sin mediciones longitudinales de Capa 3 aun.", "evidence": {}}
    if _days_since(last_attempt.get("recorded_at"), now) is None:
        return {"state": "degraded_investigate", "reason": "Fecha invalida o futura en ultimo intento de Capa 3.", "evidence": {"recorded_at": last_attempt.get("recorded_at")}}
    if not isinstance(last_attempt.get("capa3"), dict) or "error" in last_attempt["capa3"]:
        return {
            "state": "degraded_investigate",
            "reason": f"Ultimo intento de Capa 3 fallo ({last_attempt.get('capa3')}).",
            "evidence": {"recorded_at": last_attempt.get("recorded_at")},
        }

    # Parity & explicit backend=='rust' verification MUST hold on the LATEST run regardless of host load.
    latest_c3 = last_attempt["capa3"]
    if latest_c3.get("rust_backend_verified_all") is not True:
        return {
            "state": "degraded_investigate",
            "reason": "Ultima corrida de Capa 3 no confirmo rust_backend_verified_all=true.",
            "evidence": {"recorded_at": last_attempt.get("recorded_at"), "rust_backend_verified_all": latest_c3.get("rust_backend_verified_all")},
        }
    if thr.get("require_exact_parity", True) and latest_c3.get("exact_hit_parity_all") is not True:
        return {
            "state": "rollback_candidate",
            "reason": "Perdida de paridad exacta Rust vs Python en la ultima corrida de Capa 3.",
            "evidence": {"recorded_at": last_attempt.get("recorded_at"), "host_idle": bool(last_attempt.get("host_idle"))},
        }

    latest_idle = _latest_valid(records, "capa3", idle_only=True)
    latest_any = latest_idle or last_attempt
    age_days = _days_since(latest_any.get("recorded_at"), now)
    if age_days is None:
        return {"state": "degraded_investigate", "reason": "Fecha invalida en registro de Capa 3.", "evidence": {}}

    c3 = latest_any["capa3"]
    parity = c3.get("exact_hit_parity_all") is True
    backend_ok = c3.get("rust_backend_verified_all") is True
    speedup = c3.get("median_speedup")
    ci = c3.get("bootstrap_95ci_median_speedup")
    delta_med = c3.get("delta_median_ms")
    delta_ci = c3.get("delta_median_ci95_ms")
    py_med = c3.get("py_median_ms")
    rs_med = c3.get("rust_median_ms")
    evidence = {
        "recorded_at": latest_any.get("recorded_at"),
        "host_idle": bool(latest_any.get("host_idle")),
        "load_avg": latest_any.get("load_avg"),
        "age_days": age_days,
        "exact_hit_parity_all": parity,
        "rust_backend_verified_all": backend_ok,
        "py_median_ms": py_med,
        "py_median_ci95_ms": c3.get("py_median_ci95_ms"),
        "rust_median_ms": rs_med,
        "rust_median_ci95_ms": c3.get("rust_median_ci95_ms"),
        "delta_median_ms": delta_med,
        "delta_median_ci95_ms": delta_ci,
        "median_speedup": speedup,
        "bootstrap_95ci_median_speedup": ci,
        "wins_rust_faster": c3.get("wins_rust_faster"),
        "n_queries": c3.get("n_queries"),
    }
    if not backend_ok:
        return {"state": "degraded_investigate", "reason": "Registro evaluado de Capa 3 sin confirmacion rust_backend_verified_all=true.", "evidence": evidence}
    if thr.get("require_exact_parity", True) and not parity:
        return {"state": "rollback_candidate", "reason": "Perdida de paridad exacta Rust vs Python en Capa 3.", "evidence": evidence}
    if not (_is_finite_num(speedup) and _is_valid_ci(ci)):
        return {"state": "degraded_investigate", "reason": "Evidencia incompleta o no finita en Capa 3 (falta speedup o IC 95%).", "evidence": evidence}
    if age_days > review_days:
        return {"state": "review_due", "reason": f"Revision de Capa 3 vencida ({age_days}d > {review_days}d).", "evidence": evidence}
    if not latest_any.get("host_idle"):
        return {"state": "inconclusive_host_load", "reason": f"Ultima medicion Capa 3 bajo carga (speedup={speedup}x, IC 95% {ci}); repetir en reposo.", "evidence": evidence}

    if str(thr.get("rule_version") or "").strip() != "legacy_part_v":
        # Regla 3.1 (2027-01-01, por defecto y fail-closed): exige proporcion mediana >= min_sp
        # Y limite inferior IC 95% del ahorro >= min_delta_lo. Quitar min_delta_ci95_low_ms_idle
        # del spec NUNCA puede activar en silencio la regla historica sin rule_version="legacy_part_v".
        if "min_delta_ci95_low_ms_idle" not in thr or not _is_finite_num(thr.get("min_delta_ci95_low_ms_idle")):
            return {
                "state": "review_due",
                "reason": "Capa 3: no medido (falta umbral obligatorio min_delta_ci95_low_ms_idle en spec).",
                "evidence": evidence,
            }
        if not _is_valid_ci(delta_ci):
            return {
                "state": "review_due",
                "reason": "Capa 3: no medido (falta delta_median_ci95_ms valido para evaluar ahorro absoluto).",
                "evidence": evidence,
            }
        min_sp = float(thr.get("min_median_speedup_idle", 1.5))
        min_delta_lo = float(thr["min_delta_ci95_low_ms_idle"])
        sp_ok = float(speedup) >= min_sp
        delta_ok = float(delta_ci[0]) >= min_delta_lo
        if sp_ok and delta_ok:
            return {
                "state": "healthy",
                "reason": (
                    f"Capa 3 en reposo: paridad exacta, backend rust verificado, "
                    f"speedup={speedup}x (>= {min_sp}x, IC 95% {ci}) y ahorro IC95_lo={delta_ci[0]} ms (>= {min_delta_lo} ms)."
                ),
                "evidence": evidence,
            }
        if sp_ok or delta_ok:
            return {
                "state": "degraded_investigate",
                "reason": (
                    f"Capa 3 en alerta (cumple solo 1 de 2): speedup={speedup}x (meta >= {min_sp}x), "
                    f"ahorro IC95_lo={delta_ci[0]} ms (meta >= {min_delta_lo} ms)."
                ),
                "evidence": evidence,
            }
        return {
            "state": "rollback_candidate",
            "reason": (
                f"Capa 3 candidata a retiro (no cumple ninguna): speedup={speedup}x (< {min_sp}x) "
                f"y ahorro IC95_lo={delta_ci[0]} ms (< {min_delta_lo} ms)."
            ),
            "evidence": evidence,
        }

    # Regla historica Part V (solo cuando se solicita explicitamente rule_version="legacy_part_v")
    rb_below = float(thr.get("rollback_if_speedup_idle_below", 2.0))
    min_sp = float(thr.get("min_median_speedup_idle", 3.0))
    min_ci_lo = float(thr.get("min_ci95_low_speedup_idle", 2.5))
    if float(speedup) < rb_below:
        return {"state": "rollback_candidate", "reason": f"Speedup en reposo ({speedup}x) cayo bajo umbral de rollback ({rb_below}x).", "evidence": evidence}
    if float(speedup) < min_sp:
        return {"state": "degraded_investigate", "reason": f"Speedup en reposo ({speedup}x, IC 95% {ci}) por debajo de meta {min_sp}x.", "evidence": evidence}
    if float(ci[0]) < min_ci_lo:
        return {"state": "watch_ci_crosses_threshold", "reason": f"Mediana {speedup}x cumple meta, pero IC 95% inferior ({ci[0]}x) cruza bajo {min_ci_lo}x.", "evidence": evidence}
    return {"state": "healthy", "reason": f"Capa 3 en reposo: paridad exacta, backend rust verificado, speedup={speedup}x (IC 95% {ci}).", "evidence": evidence}


def _eval_quota(item: dict[str, Any], quota_now: dict[str, Any]) -> dict[str, Any]:
    thr = item.get("thresholds") or {}
    min_avail = int(thr.get("min_available_providers", 1))
    avail = quota_now.get("available_providers") or []
    pressured = quota_now.get("pressured_providers") or []
    exhausted = quota_now.get("exhausted_providers") or []
    unknown = quota_now.get("unknown_providers") or []
    evidence = {
        "quota_status": quota_now.get("status"),
        "age_seconds": quota_now.get("age_seconds"),
        "available_providers": avail,
        "pressured_providers": pressured,
        "exhausted_providers": exhausted,
        "unknown_providers": unknown,
    }
    if quota_now.get("status") != "ok":
        return {"state": "review_due", "reason": f"Snapshot de cuotas no fresco o invalido ({quota_now.get('status')}).", "evidence": evidence}
    if len(avail) < min_avail:
        return {"state": "degraded_investigate", "reason": "Ningun proveedor con ventana de cuota oficial holgada; operar en alternativas 0-cuota.", "evidence": evidence}
    if exhausted or pressured:
        return {
            "state": "healthy",
            "reason": f"Logica de cuotas activa: disponibles={avail}, presion/agotados={sorted(set(pressured + exhausted))}.",
            "evidence": evidence,
        }
    return {"state": "healthy", "reason": f"Cuotas oficiales sanas ({avail}).", "evidence": evidence}


def _latest_loop_attempt(records: list[dict[str, Any]], field: str) -> dict[str, Any] | None:
    for row in reversed(records):
        lc = row.get("loop_checks")
        if isinstance(lc, dict) and field in lc:
            return row
    return _latest_attempt(records, "loop_checks")


_HEX_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


def _validate_loop_evidence(
    ev: Any,
    *,
    now: datetime,
    review_days: float,
    label: str,
) -> tuple[bool, str, float | None]:
    """D2/A3.1: Require structured measurement evidence (strict str command/hex commit, measured_at, checked_count>=1, exit_code)."""
    if not isinstance(ev, dict):
        return False, f"{label}: no medido (declarado sin evidencia de medicion).", None
    raw_cmd = ev.get("command")
    raw_commit = ev.get("commit")
    measured_at = ev.get("measured_at")
    checked = ev.get("checked_count")
    exit_code = ev.get("exit_code")
    if (
        not isinstance(raw_cmd, str) or not raw_cmd.strip()
        or not isinstance(raw_commit, str) or not _HEX_COMMIT_RE.fullmatch(raw_commit.strip())
        or set(raw_commit.strip().lower()) == {"0"}
        or not isinstance(measured_at, str)
        or not _is_nonneg_int(checked)
        or not (isinstance(exit_code, int) and not isinstance(exit_code, bool))
    ):
        return False, f"{label}: no medido (evidencia incompleta o invalida; exige command str, measured_at ISO, commit hex, checked_count y exit_code).", None
    ev_age = _days_since(measured_at, now)
    if ev_age is None:
        return False, f"{label}: no medido (fecha measured_at invalida o futura).", None
    if int(checked) < 1:
        return False, f"{label}: no medido (checked_count=0; cero elementos revisados).", ev_age
    if ev_age > review_days:
        return False, f"Evidencia de {label} vencida ({ev_age}d > {review_days}d).", ev_age
    return True, "ok", ev_age


def _eval_loop_governance(item: dict[str, Any], records: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """Verify actual loop health signals with mandatory measurement evidence (D2/A3.1)."""
    mid = str(item.get("id") or "")
    review_days = float(item.get("review_every_days", 7))

    if mid == "s14_memory_panel_2pass":
        loop_attempt = _latest_loop_attempt(records, "s14_sensitive_leaks")
        # Check sensitive leaks FIRST so stale gold_v5 can never mask a fresh leak.
        if loop_attempt is None or not isinstance(loop_attempt.get("loop_checks"), dict):
            return {"state": "review_due", "reason": "S14 no medido: sin verificacion de fugas (loop_checks) en la serie longitudinal.", "evidence": {}}
        lc = loop_attempt["loop_checks"]
        leaks = lc.get("s14_sensitive_leaks")
        if not _is_nonneg_int(leaks):
            return {"state": "degraded_investigate", "reason": "Campo s14_sensitive_leaks ausente o invalido en loop_checks.", "evidence": lc}
        if leaks > 0:
            return {"state": "rollback_candidate", "reason": f"Fuga sensible detectada en extractos S14 ({leaks}).", "evidence": lc}
        if lc.get("declared_without_evidence"):
            return {"state": "review_due", "reason": "S14 no medido: registro declarado sin evidencia de medicion.", "evidence": lc}
        s14_ev = lc.get("s14_evidence")
        ev_ok, ev_reason, ev_age = _validate_loop_evidence(s14_ev, now=now, review_days=review_days, label="S14")
        if not ev_ok:
            return {"state": "review_due", "reason": ev_reason, "evidence": {"recorded_at": loop_attempt.get("recorded_at"), "s14_evidence": s14_ev}}
        if int(s14_ev["exit_code"]) != 0:
            return {"state": "degraded_investigate", "reason": f"S14 medicion fallo con exit_code={s14_ev['exit_code']}.", "evidence": s14_ev}
        loop_age = _days_since(loop_attempt.get("recorded_at"), now)
        eff_age = max(loop_age, ev_age) if (loop_age is not None and ev_age is not None) else None
        if eff_age is None or eff_age > review_days:
            return {"state": "review_due", "reason": f"Verificacion de fugas S14 vencida ({eff_age}d > {review_days}d).", "evidence": {"loop_age_days": eff_age, "s14_evidence": s14_ev}}
        gold_state, gold_reason, gold_ev = _check_gold_v5_status(records, now, review_days)
        if gold_state != "healthy":
            return {"state": gold_state, "reason": f"S14: {gold_reason}", "evidence": {**gold_ev, "s14_evidence": s14_ev}}
        maturity = item.get("maturity_gate_until")
        return {
            "state": "healthy",
            "reason": f"S14 medido y verificado (0 fugas en {s14_ev['checked_count']} revisadas, gold v5 0 fallos, edad {eff_age}d; ventana madurez hasta {maturity}).",
            "evidence": {"loop_age_days": eff_age, "maturity_gate_until": maturity, "s14_evidence": s14_ev, **gold_ev},
        }

    if mid == "csi_v2_atif_carril_b":
        loop_attempt = _latest_loop_attempt(records, "csi_carril_b_regressions")
        if loop_attempt is None or not isinstance(loop_attempt.get("loop_checks"), dict):
            return {"state": "review_due", "reason": "CSI v2 no medido: sin verificacion de lazo (loop_checks) registrada en la serie longitudinal.", "evidence": {}}
        lc = loop_attempt["loop_checks"]
        csi_ev = lc.get("csi_evidence")
        if lc.get("csi_status") == "not_measured" or (
            isinstance(csi_ev, dict) and csi_ev.get("checked_count") == 0 and csi_ev.get("exit_code") in (5, 124)
        ):
            reason_nm = (csi_ev.get("reason") if isinstance(csi_ev, dict) else None) or "not_measured"
            return {"state": "review_due", "reason": f"CSI v2 no medido ({reason_nm}).", "evidence": {"recorded_at": loop_attempt.get("recorded_at"), "csi_evidence": csi_ev}}
        regs = lc.get("csi_carril_b_regressions")
        if not _is_nonneg_int(regs):
            return {"state": "degraded_investigate", "reason": "Campo csi_carril_b_regressions ausente o invalido en loop_checks.", "evidence": lc}
        if regs > 0 or lc.get("atif_all_passed") is False:
            return {"state": "rollback_candidate", "reason": "Regresion Carril B o fallo ATIF detectado en CSI v2.", "evidence": lc}
        if lc.get("atif_all_passed") is not True:
            return {"state": "degraded_investigate", "reason": "CSI v2 sin confirmacion booleana atif_all_passed=true.", "evidence": lc}
        if lc.get("declared_without_evidence"):
            return {"state": "review_due", "reason": "CSI v2 no medido: registro declarado sin evidencia de medicion.", "evidence": lc}
        ev_ok, ev_reason, ev_age = _validate_loop_evidence(csi_ev, now=now, review_days=review_days, label="CSI v2")
        if not ev_ok:
            return {"state": "review_due", "reason": ev_reason, "evidence": {"recorded_at": loop_attempt.get("recorded_at"), "csi_evidence": csi_ev}}
        if int(csi_ev["exit_code"]) != 0:
            return {"state": "rollback_candidate", "reason": f"Pruebas CSI v2 fallaron con exit_code={csi_ev['exit_code']}.", "evidence": csi_ev}
        rec_age = _days_since(loop_attempt.get("recorded_at"), now)
        eff_age = max(rec_age, ev_age) if (rec_age is not None and ev_age is not None) else None
        if eff_age is None or eff_age > review_days:
            return {"state": "review_due", "reason": f"Verificacion CSI v2 vencida ({eff_age}d > {review_days}d).", "evidence": {"age_days": eff_age, "csi_evidence": csi_ev}}
        return {
            "state": "healthy",
            "reason": f"CSI v2 medido y verificado ({csi_ev['checked_count']} pruebas ATIF verdes, 0 regresiones Carril B, edad {eff_age}d).",
            "evidence": {"age_days": eff_age, "csi_evidence": csi_ev},
        }

    return {"state": "review_due", "reason": f"Familia loop_governance sin verificador especifico para {mid}.", "evidence": {}}


def _eval_closeout_governance(item: dict[str, Any], records: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """Evaluate DAG closeout guard & live plan-board closeout integration (0-quota)."""
    mid = str(item.get("id") or "")
    review_days = float(item.get("review_every_days", 14))
    thr = item.get("thresholds") or {}
    attempt = _latest_attempt(records, "closeout_governance")
    if attempt is None:
        return {"state": "review_due", "reason": f"Sin mediciones longitudinales de closeout_governance para {mid}.", "evidence": {}}
    cg = attempt.get("closeout_governance")
    age = _days_since(attempt.get("recorded_at"), now)
    if age is None or not isinstance(cg, dict) or "error" in cg:
        return {"state": "degraded_investigate", "reason": f"Registro closeout_governance invalido para {mid}.", "evidence": {"recorded_at": attempt.get("recorded_at")}}
    ev = {"recorded_at": attempt.get("recorded_at"), "age_days": age, **cg}
    if cg.get("status") == "not_measured":
        return {"state": "review_due", "reason": f"closeout_governance no medido ({cg.get('reason') or 'timeout_expired'}) para {mid}.", "evidence": ev}

    if mid == "closeout_tree_guard_d2":
        guard_ms = cg.get("guard_ms")
        open_ok = cg.get("open_cords_detected")
        has_fo = cg.get("svg_has_foreign_object")
        if not (_is_finite_num(guard_ms) and isinstance(open_ok, bool) and isinstance(has_fo, bool)):
            return {"state": "degraded_investigate", "reason": "Evidencia incompleta en closeout_tree_guard_d2.", "evidence": ev}
        max_ms = float(thr.get("max_guard_ms", 150.0))
        if float(guard_ms) > max_ms:
            return {"state": "rollback_candidate", "reason": f"guard_ms={guard_ms} ms supera techo {max_ms} ms.", "evidence": ev}
        if thr.get("require_zero_open_cords_on_pass", True) and not open_ok:
            return {"state": "rollback_candidate", "reason": "El guardian no detecto cabos abiertos en fixture de falsacion.", "evidence": ev}
        if thr.get("forbid_svg_foreign_object", True) and has_fo:
            return {"state": "rollback_candidate", "reason": "El SVG exportado contiene foreignObject prohibido.", "evidence": ev}
        if age > review_days:
            return {"state": "review_due", "reason": f"Medicion closeout_tree_guard_d2 vencida ({age}d > {review_days}d).", "evidence": ev}
        return {"state": "healthy", "reason": f"closeout_tree_guard sano (guard_ms={guard_ms} ms, 0 foreignObject, edad {age}d).", "evidence": ev}

    if mid == "v34_plan_board_live_closeout_guard":
        tests_ok = cg.get("plan_board_guard_tests_passed")
        fail_closed = cg.get("fail_closed_verified")
        pollution = cg.get("canonical_test_pollution")
        has_fo = cg.get("svg_has_foreign_object")
        if not (isinstance(tests_ok, bool) and isinstance(fail_closed, bool) and _is_nonneg_int(pollution) and isinstance(has_fo, bool)):
            return {"state": "degraded_investigate", "reason": "Evidencia incompleta en v34_plan_board_live_closeout_guard.", "evidence": ev}
        if not tests_ok or (thr.get("require_fail_closed_if_guard_missing", True) and not fail_closed):
            return {"state": "rollback_candidate", "reason": "Fallo en suite viva de plan-board closeout o modo fail-closed.", "evidence": ev}
        if thr.get("require_zero_canonical_test_pollution", True) and int(pollution) > 0:
            return {"state": "rollback_candidate", "reason": f"Contaminacion en log canonico desde tests ({pollution}).", "evidence": ev}
        if thr.get("forbid_svg_foreign_object", True) and has_fo:
            return {"state": "rollback_candidate", "reason": "El SVG exportado contiene foreignObject prohibido.", "evidence": ev}
        if age > review_days:
            return {"state": "review_due", "reason": f"Medicion v34_plan_board_live_closeout_guard vencida ({age}d > {review_days}d).", "evidence": ev}
        return {"state": "healthy", "reason": f"plan-board closeout guard sano (0 contaminacion, fail-closed ok, edad {age}d).", "evidence": ev}

    return {"state": "review_due", "reason": f"Familia closeout_governance sin verificador especifico para {mid}.", "evidence": ev}


def _eval_model_performance(item: dict[str, Any], records: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """Evaluate runtime telemetry bridges, direct session harvester & paired self-diagnosis."""
    mid = str(item.get("id") or "")
    review_days = float(item.get("review_every_days", 14))
    thr = item.get("thresholds") or {}
    attempt = _latest_attempt(records, "model_performance")
    if attempt is None:
        return {"state": "review_due", "reason": f"Sin mediciones longitudinales de model_performance para {mid}.", "evidence": {}}
    mp = attempt.get("model_performance")
    age = _days_since(attempt.get("recorded_at"), now)
    if age is None or not isinstance(mp, dict) or "error" in mp:
        return {"state": "degraded_investigate", "reason": f"Registro model_performance invalido para {mid}.", "evidence": {"recorded_at": attempt.get("recorded_at")}}
    ev = {"recorded_at": attempt.get("recorded_at"), "age_days": age, **mp}
    if mp.get("status") == "not_measured":
        return {"state": "review_due", "reason": f"model_performance no medido ({mp.get('reason') or 'timeout_expired'}) para {mid}.", "evidence": ev}

    if mid == "runtime_model_self_diagnosis_paired_ci":
        accepted = mp.get("accepted_rank_rows")
        zero_bridge = mp.get("zero_bridge_interference")
        if not (_is_nonneg_int(accepted) and isinstance(zero_bridge, bool)):
            return {"state": "degraded_investigate", "reason": "Evidencia incompleta en runtime_model_self_diagnosis_paired_ci.", "evidence": ev}
        if thr.get("require_zero_bridge_interference", True) and not zero_bridge:
            return {"state": "rollback_candidate", "reason": "Interferencia detectada en puentes de telemetria runtime.", "evidence": ev}
        if int(accepted) < 1:
            return {"state": "rollback_candidate", "reason": "model_router rank sin filas runtime aceptadas (accepted=0).", "evidence": ev}
        if age > review_days:
            return {"state": "review_due", "reason": f"Medicion model_performance vencida ({age}d > {review_days}d).", "evidence": ev}
        return {"state": "healthy", "reason": f"Telemetria runtime sana (accepted={accepted}, 0 interferencia puentes, edad {age}d).", "evidence": ev}

    if mid == "v34_direct_session_telemetry":
        suff_arms = mp.get("sufficient_arms")
        zero_leak = mp.get("zero_prompt_leak")
        crash_ok = mp.get("idempotent_crash_recovery")
        if not (_is_nonneg_int(suff_arms) and isinstance(zero_leak, bool) and isinstance(crash_ok, bool)):
            return {"state": "degraded_investigate", "reason": "Evidencia incompleta en v34_direct_session_telemetry.", "evidence": ev}
        if thr.get("require_zero_prompt_leak", True) and not zero_leak:
            return {"state": "rollback_candidate", "reason": "Fuga de prompt/secreto detectada en cosechador directo.", "evidence": ev}
        if thr.get("require_idempotent_crash_recovery", True) and not crash_ok:
            return {"state": "rollback_candidate", "reason": "Fallo en idempotencia/recuperacion crash-safe del cosechador.", "evidence": ev}
        min_arms = int(thr.get("min_sufficient_arms", 1))
        if int(suff_arms) < min_arms:
            return {"state": "degraded_investigate", "reason": f"Brazos suficientes ({suff_arms}) por debajo de meta {min_arms}.", "evidence": ev}
        if age > review_days:
            return {"state": "review_due", "reason": f"Medicion v34_direct_session_telemetry vencida ({age}d > {review_days}d).", "evidence": ev}
        return {"state": "healthy", "reason": f"Cosechador directo sano ({suff_arms} brazos suficientes, 0 fugas, crash-safe ok, edad {age}d).", "evidence": ev}

    return {"state": "review_due", "reason": f"Familia model_performance sin verificador especifico para {mid}.", "evidence": ev}


def _eval_memory_shadow(item: dict[str, Any], records: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """Evaluate Wave 3B Anti-Funes shadow lane (A-MAC latency, <=2048 B, LongMemEval CI95, S14 freeze)."""
    mid = str(item.get("id") or "")
    review_days = float(item.get("review_every_days", 14))
    thr = item.get("thresholds") or {}
    attempt = _latest_attempt(records, "memory_shadow")
    if attempt is None:
        return {"state": "review_due", "reason": f"Sin mediciones longitudinales de memory_shadow para {mid}.", "evidence": {}}
    ms = attempt.get("memory_shadow")
    age = _days_since(attempt.get("recorded_at"), now)
    if age is None or not isinstance(ms, dict) or "error" in ms:
        return {"state": "degraded_investigate", "reason": f"Registro memory_shadow invalido para {mid}.", "evidence": {"recorded_at": attempt.get("recorded_at")}}
    ev = {"recorded_at": attempt.get("recorded_at"), "age_days": age, **ms}
    if ms.get("status") == "not_measured":
        return {"state": "review_due", "reason": f"memory_shadow no medido ({ms.get('reason') or 'timeout_expired'}) para {mid}.", "evidence": ev}

    amac_p95 = ms.get("amac_p95_ms")
    ret_bytes = ms.get("retentive_bytes")
    ci_low = ms.get("longmemeval_ci95_low_diff")
    abs_acc = ms.get("abs_accuracy")
    diff_empty = ms.get("experience_memory_diff_empty")
    if not (
        _is_finite_num(amac_p95)
        and _is_nonneg_int(ret_bytes)
        and _is_finite_num(ci_low)
        and _is_finite_num(abs_acc)
        and isinstance(diff_empty, bool)
    ):
        return {"state": "degraded_investigate", "reason": f"Evidencia incompleta en memory_shadow ({mid}).", "evidence": ev}
    if thr.get("require_zero_experience_memory_diff", True) and not diff_empty:
        return {"state": "rollback_candidate", "reason": "Violacion de INV-S14-FREEZE: experience_memory.py tiene diff.", "evidence": ev}
    max_p95 = float(thr.get("max_amac_p95_ms", 65.0))
    if float(amac_p95) > max_p95:
        return {"state": "rollback_candidate", "reason": f"amac_p95_ms={amac_p95} ms supera techo {max_p95} ms.", "evidence": ev}
    max_bytes = int(thr.get("max_retentive_bytes", 2048))
    if int(ret_bytes) > max_bytes:
        return {"state": "rollback_candidate", "reason": f"Bloque retentivo ({ret_bytes} B) supera tope {max_bytes} B.", "evidence": ev}
    min_ci_low = float(thr.get("min_longmemeval_ci95_low_diff", 0.0))
    if float(ci_low) < min_ci_low:
        return {"state": "rollback_candidate", "reason": f"IC 95% inferior LongMemEval ({ci_low}) cae bajo {min_ci_low}.", "evidence": ev}
    min_abs = float(thr.get("min_abs_accuracy", 0.85))
    if float(abs_acc) < min_abs:
        return {"state": "degraded_investigate", "reason": f"ABS accuracy ({abs_acc}) por debajo de meta {min_abs}.", "evidence": ev}
    if age > review_days:
        return {"state": "review_due", "reason": f"Medicion memory_shadow vencida ({age}d > {review_days}d).", "evidence": ev}
    return {
        "state": "healthy",
        "reason": f"Anti-Funes shadow sano (p95={amac_p95} ms, {ret_bytes} B, CI95_lo={ci_low}, ABS={abs_acc}, S14 intacto, edad {age}d).",
        "evidence": ev,
    }


def _resolve_metric_path(record: dict[str, Any], path: str) -> Any:
    cur: Any = record
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _eval_generic_threshold(item: dict[str, Any], records: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """Generic numeric threshold evaluator so external repos can define custom migrations in migrations-watch.json."""
    thr = item.get("thresholds") or {}
    metric_path = str(thr.get("metric_path") or "").strip()
    operator = str(thr.get("operator") or ">=").strip()
    target_val = thr.get("threshold")
    review_days = int(item.get("review_every_days") or 30)
    if not metric_path or target_val is None:
        return {"state": "review_due", "reason": "Migracion generica sin metric_path/threshold configurados.", "evidence": {}}

    matched: list[tuple[dict[str, Any], float]] = []
    for rec in records:
        val = _resolve_metric_path(rec, metric_path)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            matched.append((rec, float(val)))
    if not matched:
        return {"state": "review_due", "reason": f"Sin mediciones para metric_path={metric_path}.", "evidence": {"metric_path": metric_path}}

    latest_rec, latest_val = matched[-1]
    age = _age_days(latest_rec, now)
    t_num = float(target_val)
    ops = {
        "<=": latest_val <= t_num,
        "<": latest_val < t_num,
        ">=": latest_val >= t_num,
        ">": latest_val > t_num,
        "==": latest_val == t_num,
    }
    passed = ops.get(operator, False)
    ev = {"metric_path": metric_path, "latest_value": latest_val, "operator": operator, "threshold": t_num, "age_days": age}
    if not passed:
        return {"state": "rollback_candidate", "reason": f"{metric_path}={latest_val} falla condicion {operator} {t_num}.", "evidence": ev}
    if age > review_days:
        return {"state": "review_due", "reason": f"Medicion {metric_path} vencida ({age}d > {review_days}d).", "evidence": ev}
    return {"state": "healthy", "reason": f"{metric_path}={latest_val} cumple {operator} {t_num} (edad {age}d).", "evidence": ev}


def evaluate_migrations_watch(
    *,
    watch_spec_path: Path = WATCH_SPEC_DEFAULT,
    ledger_path: Path = LEDGER_DEFAULT,
    quota_snapshot: dict[str, Any] | None = None,
    now: datetime | None = None,
    families: set[str] | None = None,
) -> dict[str, Any]:
    """Evaluate all declared migrations against longitudinal ledger & current quotas."""
    now_dt = now or datetime.now(UTC)
    if not watch_spec_path.is_file():
        return {"status": "missing_spec", "overall_state": "review_due", "migrations": [], "counts": {}, "total_records": 0, "corrupt_lines": 0}
    try:
        spec = json.loads(watch_spec_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "invalid_spec", "overall_state": "degraded_investigate", "migrations": [], "counts": {}, "total_records": 0, "corrupt_lines": 0}
    if not isinstance(spec, dict) or not isinstance(spec.get("migrations"), list):
        return {"status": "invalid_spec", "overall_state": "degraded_investigate", "migrations": [], "counts": {}, "total_records": 0, "corrupt_lines": 0}

    records, corrupt_lines = load_ledger_with_integrity(ledger_path)
    quota_now = quota_snapshot if quota_snapshot is not None else read_quota_snapshot(now=now_dt)

    declared_families = {
        str(item.get("metric_family") or "")
        for item in spec["migrations"]
        if isinstance(item, dict) and str(item.get("metric_family") or "")
    }
    if families is not None:
        unknown_families = sorted(families - declared_families)
        if unknown_families or not families:
            return {
                "status": "invalid_families",
                "evaluated_at": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "overall_state": "degraded_investigate",
                "unknown_families": unknown_families,
                "total_migrations": 0,
                "total_records": len(records),
                "idle_records": sum(1 for r in records if r.get("host_idle")),
                "corrupt_lines": corrupt_lines,
                "counts": {},
                "quota_snapshot": quota_now,
                "migrations": [],
            }

    evaluated: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    worst = "degraded_investigate" if corrupt_lines > 0 else "healthy"
    for item in spec["migrations"]:
        if not isinstance(item, dict):
            continue
        family = str(item.get("metric_family") or "")
        if families is not None and family not in families:
            continue
        if family == "capa1":
            res = _eval_capa1(item, records, now_dt)
        elif family == "capa3":
            res = _eval_capa3(item, records, now_dt)
        elif family == "quota":
            res = _eval_quota(item, quota_now)
        elif family == "closeout_governance":
            res = _eval_closeout_governance(item, records, now_dt)
        elif family == "model_performance":
            res = _eval_model_performance(item, records, now_dt)
        elif family == "memory_shadow":
            res = _eval_memory_shadow(item, records, now_dt)
        elif family == "generic_threshold":
            res = _eval_generic_threshold(item, records, now_dt)
        else:
            res = _eval_loop_governance(item, records, now_dt)
        state = res["state"]
        counts[state] = counts.get(state, 0) + 1
        if STATES_ORDER.get(state, 0) > STATES_ORDER.get(worst, 0):
            worst = state
        evaluated.append({
            "id": item.get("id"),
            "title": item.get("title"),
            "category": item.get("category"),
            "review_every_days": item.get("review_every_days"),
            "state": state,
            "reason": res["reason"],
            "rollback_condition": item.get("rollback_condition"),
            "rollback_command": item.get("rollback_command"),
            "evidence": res.get("evidence") or {},
        })

    return {
        "evaluated_at": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "overall_state": worst,
        "total_migrations": len(evaluated),
        "total_records": len(records),
        "idle_records": sum(1 for r in records if r.get("host_idle")),
        "corrupt_lines": corrupt_lines,
        "counts": counts,
        "quota_snapshot": quota_now,
        "migrations": evaluated,
    }


_IND_SECRET_PATTERNS = (
    re.compile(r"\b(?:github_pat_[A-Za-z0-9_]{20,}|gh[opusr]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_\-\.\+/=]{16,}|sk-[A-Za-z0-9_\-\.\+/=]{16,})\b"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bxox[abprs]-[0-9A-Za-z-]{10,}\b"),
    re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9_\-\.\+/=]{16,}\b", re.IGNORECASE),
    re.compile(r"\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqp|amqps|mssql)://[^/\s:@\"'`]{1,64}:([^/\s@\"'`]{4,128})@[^\s\"'`]+", re.IGNORECASE),
    re.compile(r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[0-1])(?:\.\d{1,3}){2}|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.\d{1,3}){2}(?!/(?:[0-2]?\d|3[01])\b))\b"),
    re.compile(r"\b[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.tail[0-9a-f]{4,}\.ts\.net\b", re.IGNORECASE),
)
_IND_KV_SECRET_RE = re.compile(
    r"(?i)(?:password|passwd|passphrase|secret|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key)\b['\"]?\s*[:=]\s*['\"]?([A-Za-z0-9_./+=-]{12,})['\"]?"
)
_IND_PLACEHOLDER_RE = re.compile(r"(?i)(?:redacted|placeholder|example|changeme|dummy|fixture_|abcdefgh1234|\$\{|<[^>]+>)")


def _independent_secret_hits(text: str) -> int:
    """Second independent secret detector for S14 (counts only; never returns matched strings)."""
    if not text:
        return 0
    hits = 0
    for rx in _IND_SECRET_PATTERNS:
        for m in rx.finditer(text):
            if m.lastindex and _IND_PLACEHOLDER_RE.search(m.group(1)):
                continue
            hits += 1
    for m in _IND_KV_SECRET_RE.finditer(text):
        val = m.group(1)
        if not _IND_PLACEHOLDER_RE.search(val):
            hits += 1
    return hits


def _git_head_short(repo_root: Path = ROOT) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
            text=True, capture_output=True, check=False, timeout=10,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "unknown"


def measure_s14_sensitive_leaks(
    *,
    memory_dir: Path | None = None,
    since_iso: str = "2026-12-05T00:00:00Z",
    repo_root: Path = ROOT,
) -> dict[str, Any]:
    """D2/A3.2: Scan S14-approved memory excerpts (human + panel since 2026-12-05) with two independent detectors.

    Records ONLY counts and structured provenance; never emits text or secret values.
    """
    mem = memory_dir or (repo_root / "memory")
    decisions_path = mem / "review-decisions.jsonl"
    receipts_dir = mem / "review-receipts"
    events_path = mem / "experience-events.jsonl"
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    commit_sha = _git_head_short(repo_root)
    since_dt = _parse_iso(since_iso) or datetime(2026, 12, 5, tzinfo=UTC)

    # 1) Map decision_sha256 -> context_id from review-receipts
    ctx_by_sha: dict[str, str] = {}
    read_errors = 0
    if receipts_dir.is_dir():
        for rec_p in sorted(receipts_dir.glob("*.json")):
            try:
                data = json.loads(rec_p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                read_errors += 1
                continue
            for entry in (data.get("applied") or []):
                if not isinstance(entry, dict):
                    continue
                cid = entry.get("context_id") or (entry.get("reversal") or {}).get("context_id")
                dsha = entry.get("decision_sha256")
                if cid and dsha:
                    ctx_by_sha[str(dsha)] = str(cid)

    # 2) Collect approved context_ids since 2026-12-05 (human & panel)
    approved_cids: dict[str, str] = {}
    unresolved_approvals = 0
    if decisions_path.is_file():
        try:
            dec_lines = decisions_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            dec_lines = []
            read_errors += 1
        for ln in dec_lines:
            if not ln.strip():
                continue
            try:
                row = json.loads(ln)
            except json.JSONDecodeError:
                read_errors += 1
                continue
            if not isinstance(row, dict):
                continue
            if row.get("decision") != "approve" or row.get("status") != "applied":
                continue
            reviewer = str(row.get("reviewer") or "").strip().lower()
            if reviewer not in {"human", "panel"}:
                continue
            t_dec = _parse_iso(row.get("decided_at") or row.get("recorded_at"))
            if t_dec is None or t_dec < since_dt:
                continue
            cid = str(row.get("context_id") or ctx_by_sha.get(str(row.get("decision_sha256") or "")) or "").strip()
            if cid:
                approved_cids[cid] = reviewer
            elif str(row.get("item_kind") or row.get("kind") or "").strip().lower() != "alias":
                unresolved_approvals += 1

    # 3) Load matching excerpts from experience-events.jsonl (+ rotated .gz siblings)
    excerpts_by_cid: dict[str, list[str]] = {}
    if approved_cids and mem.is_dir():
        ev_sources = sorted(mem.glob(f"{events_path.name}.*.gz"))
        if events_path.is_file():
            ev_sources.append(events_path)
        for src in ev_sources:
            opener = gzip.open if src.suffix == ".gz" else open
            try:
                with opener(src, "rt", encoding="utf-8", errors="ignore") as fh:
                    for raw in fh:
                        if not raw.strip():
                            continue
                        try:
                            ev = json.loads(raw)
                        except json.JSONDecodeError:
                            read_errors += 1
                            continue
                        if not isinstance(ev, dict):
                            continue
                        cid = str(ev.get("context_id") or ev.get("id") or "").strip()
                        if cid not in approved_cids:
                            continue
                        parts = [
                            str(ev.get(k) or "")
                            for k in ("title", "summary", "decision", "outcome", "excerpt", "text")
                            if ev.get(k)
                        ]
                        if parts:
                            excerpts_by_cid.setdefault(cid, []).append("\n".join(parts))
            except OSError:
                read_errors += 1
                continue

    # 4) Run two independent detectors over every approved excerpt (counts ONLY)
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import scan_secret_literals as ssl  # noqa: PLC0415

    checked_count = 0
    human_checked = 0
    panel_checked = 0
    missing_excerpt_count = 0
    leaked_items = 0
    det1_hits = 0
    det2_hits = 0
    for cid, reviewer in sorted(approved_cids.items()):
        blobs = excerpts_by_cid.get(cid)
        if not blobs:
            missing_excerpt_count += 1
            continue
        checked_count += 1
        if reviewer == "human":
            human_checked += 1
        else:
            panel_checked += 1
        combined = "\n".join(blobs)
        h1 = len(ssl.scan_text(Path("s14_excerpt.txt"), combined, include_private_ips=True))
        h2 = _independent_secret_hits(combined)
        det1_hits += h1
        det2_hits += h2
        if h1 > 0 or h2 > 0:
            leaked_items += 1

    # Fail closed if any approved item lacked a resolvable context_id/excerpt or any file had read/parse errors.
    exit_code = 0 if (unresolved_approvals == 0 and missing_excerpt_count == 0 and read_errors == 0) else 1
    return {
        "s14_sensitive_leaks": leaked_items,
        "s14_evidence": {
            "command": f"autopoiesis_longitudinal.py measure-s14 --since {since_iso[:10]}",
            "measured_at": now_iso,
            "commit": commit_sha,
            "approved_total": len(approved_cids) + unresolved_approvals,
            "checked_count": checked_count,
            "unresolved_approvals": unresolved_approvals,
            "missing_excerpt_count": missing_excerpt_count,
            "read_errors": read_errors,
            "human_checked": human_checked,
            "panel_checked": panel_checked,
            "detector1_hits": det1_hits,
            "detector2_hits": det2_hits,
            "exit_code": exit_code,
        },
    }


def measure_csi_carril_b(
    *,
    test_path: Path | None = None,
    repo_root: Path = ROOT,
    timeout: int = 60,
) -> dict[str, Any]:
    """D2/A3.3: Measure CSI v2 ATIF / Carril B regressions by actually running its test suite."""
    tpath = test_path or (repo_root / "tests" / "test_csi_atif_graduated.py")
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    commit_sha = _git_head_short(repo_root)
    try:
        rel_cmd = str(tpath.relative_to(repo_root))
    except ValueError:
        rel_cmd = str(tpath)
    cmd_str = f"pytest -q -p no:cacheprovider {rel_cmd}"
    if not tpath.is_file():
        return {
            "csi_status": "not_measured",
            "atif_all_passed": None,
            "csi_carril_b_regressions": 0,
            "csi_evidence": {
                "command": cmd_str,
                "measured_at": now_iso,
                "commit": commit_sha,
                "checked_count": 0,
                "passed_count": 0,
                "failed_count": 0,
                "exit_code": 5,
                "reason": "missing_test_file",
            },
        }
    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tpath)],
            cwd=repo_root,
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
        rc = proc.returncode
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        return {
            "csi_status": "not_measured",
            "atif_all_passed": None,
            "csi_carril_b_regressions": 0,
            "csi_evidence": {
                "command": cmd_str,
                "measured_at": now_iso,
                "commit": commit_sha,
                "checked_count": 0,
                "passed_count": 0,
                "failed_count": 0,
                "exit_code": 124,
                "reason": "timeout_expired",
            },
        }
    m_pass = re.search(r"(\d+)\s+passed", out)
    m_fail = re.search(r"(\d+)\s+failed", out)
    m_err = re.search(r"(\d+)\s+error", out)
    passed = int(m_pass.group(1)) if m_pass else 0
    failed = int(m_fail.group(1)) if m_fail else 0
    errors = int(m_err.group(1)) if m_err else 0
    checked = passed + failed + errors
    regressions = failed + errors + (1 if (rc != 0 and failed == 0 and errors == 0 and checked > 0) else 0)
    return {
        "atif_all_passed": (rc == 0 and checked > 0 and regressions == 0),
        "csi_carril_b_regressions": regressions,
        "csi_evidence": {
            "command": cmd_str,
            "measured_at": now_iso,
            "commit": commit_sha,
            "checked_count": checked,
            "passed_count": passed,
            "failed_count": regressions,
            "exit_code": rc,
        },
    }


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _run_cmd_safe(cmd: list[str], *, cwd: Path = ROOT, timeout: int = 120) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, check=False, timeout=timeout)
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return -124, "", f"timeout_expired ({timeout}s)"


def _run_json_cmd(cmd: list[str], *, cwd: Path = ROOT, timeout: int = 120) -> tuple[int, dict[str, Any] | None]:
    rc, stdout, _stderr = _run_cmd_safe(cmd, cwd=cwd, timeout=timeout)
    if rc == -124:
        return -124, {"status": "not_measured", "reason": "timeout_expired", "timeout_s": timeout}
    raw = stdout.strip()
    if not raw:
        return rc, None
    try:
        return rc, json.loads(raw)
    except json.JSONDecodeError:
        idx = raw.rfind("\n{")
        if idx == -1:
            idx = raw.find("{")
        if idx != -1:
            try:
                return rc, json.loads(raw[idx:])
            except json.JSONDecodeError:
                pass
    return rc, None


def collect_v34_snapshot() -> dict[str, Any]:
    """Collect live 0-quota metrics for closeout_governance, model_performance, and memory_shadow.

    When executed in a sanitized public clone lacking private workspace collectors/fixtures,
    reports explicit `status: skipped_private_collector` per section instead of emitting
    misleading failure booleans.
    """
    py = sys.executable
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    load_avg = [round(x, 2) for x in os.getloadavg()] if hasattr(os, "getloadavg") else [0.0, 0.0, 0.0]

    # 1) closeout_governance (0-quota probe on valid + open-cord fixtures + node guard test)
    cg_reqs = [
        ROOT / "contracts" / "fixtures" / "v33_closeout_valid.json",
        ROOT / "contracts" / "fixtures" / "v33_closeout_open_cord.json",
        ROOT / "tools" / "plan-board-mcp" / "test" / "closeout-guard-integration.test.mjs",
    ]
    cg_missing = [str(p.relative_to(ROOT)) for p in cg_reqs if not p.is_file()]
    cg: dict[str, Any] = {}
    if cg_missing:
        cg = {"status": "skipped_private_collector", "missing_private_files": cg_missing}
    else:
        with tempfile.TemporaryDirectory() as td:
            tmp_d2 = Path(td) / "probe.d2"
            tmp_svg = Path(td) / "probe.svg"
            rc_ok, d_ok = _run_json_cmd([
                py, str(ROOT / "scripts" / "closeout_tree_guard.py"),
                "--tree", str(ROOT / "contracts" / "fixtures" / "v33_closeout_valid.json"),
                "--d2-out", str(tmp_d2),
                "--render-svg", str(tmp_svg),
                "--json",
            ], timeout=20)
            rc_open, d_open = _run_json_cmd([
                py, str(ROOT / "scripts" / "closeout_tree_guard.py"),
                "--tree", str(ROOT / "contracts" / "fixtures" / "v33_closeout_open_cord.json"),
                "--json",
            ], timeout=20)
            svg_has_fo = True
            if tmp_svg.is_file():
                svg_has_fo = "foreignObject" in tmp_svg.read_text(encoding="utf-8", errors="ignore")
            perf_log = ROOT / "memory" / "model-performance.jsonl"
            lines_before = len(perf_log.read_text(encoding="utf-8").splitlines()) if perf_log.is_file() else 0
            node_rc, _, _ = _run_cmd_safe(
                ["node", "--test", str(ROOT / "tools" / "plan-board-mcp" / "test" / "closeout-guard-integration.test.mjs")],
                cwd=ROOT, timeout=30,
            )
            lines_after = len(perf_log.read_text(encoding="utf-8").splitlines()) if perf_log.is_file() else 0
            if -124 in (rc_ok, rc_open, node_rc):
                cg = {"status": "not_measured", "reason": "timeout_expired"}
            else:
                cg = {
                    "guard_ms": (d_ok or {}).get("guard_ms") if rc_ok == 0 else None,
                    "open_cords_detected": bool(rc_open != 0 and len((d_open or {}).get("open_cords") or []) >= 1),
                    "svg_has_foreign_object": svg_has_fo,
                    "plan_board_guard_tests_passed": node_rc == 0,
                    "fail_closed_verified": node_rc == 0,
                    "canonical_test_pollution": max(0, lines_after - lines_before),
                }

    # 2) model_performance (0-quota self-diagnosis + model_router rank + direct harvester & bridge tests)
    mp_reqs = [
        ROOT / "scripts" / "model_router.py",
        ROOT / "tests" / "test_direct_session_telemetry.py",
    ]
    mp_missing = [str(p.relative_to(ROOT)) for p in mp_reqs if not p.is_file()]
    if mp_missing:
        mp = {"status": "skipped_private_collector", "missing_private_files": mp_missing}
    else:
        rc_diag, d_diag = _run_json_cmd([py, str(ROOT / "scripts" / "model_self_diagnosis.py"), "--json"], timeout=20)
        rc_rank, d_rank = _run_json_cmd([py, str(ROOT / "scripts" / "model_router.py"), "rank", "--json"], timeout=20)
        harv_rc, _, _ = _run_cmd_safe(
            [py, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", str(ROOT / "tests" / "test_direct_session_telemetry.py")],
            cwd=ROOT, timeout=30,
        )
        bridge_rc, _, _ = _run_cmd_safe(
            [py, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", str(ROOT / "tests" / "test_model_self_diagnosis.py")],
            cwd=ROOT, timeout=30,
        )
        if -124 in (rc_diag, rc_rank, harv_rc, bridge_rc):
            mp = {"status": "not_measured", "reason": "timeout_expired"}
        else:
            suff_arms = sum(1 for a in ((d_diag or {}).get("arms") or []) if a.get("status") == "SUFFICIENT")
            accepted_rows = int(((d_rank or {}).get("source_rows") or {}).get("accepted") or 0) if rc_rank == 0 else 0
            mp = {
                "sufficient_arms": suff_arms if rc_diag == 0 else 0,
                "accepted_rank_rows": accepted_rows,
                "zero_prompt_leak": harv_rc == 0,
                "idempotent_crash_recovery": harv_rc == 0,
                "zero_bridge_interference": bridge_rc == 0,
            }

    # 3) memory_shadow (0-quota A-MAC shadow-diff + LongMemEval-Penta + populated retentive-block + S14 git diff)
    ms_reqs = [
        ROOT / "memory" / "experience-events.jsonl",
        ROOT / "scripts" / "experience_memory.py",
    ]
    ms_missing = [str(p.relative_to(ROOT)) for p in ms_reqs if not p.is_file()]
    if ms_missing:
        ms = {"status": "skipped_private_collector", "missing_private_files": ms_missing}
    else:
        rc_sd, d_sd = _run_json_cmd([py, str(ROOT / "scripts" / "anti_funes_shadow.py"), "shadow-diff", "--json"], timeout=60)
        rc_lm, d_lm = _run_json_cmd([
            py, str(ROOT / "scripts" / "evaluate_longmemeval_penta.py"),
            "--cases", str(ROOT / "evals" / "longmemeval-penta" / "v1" / "cases.jsonl"),
            "--require-abs-stratum", "--json",
        ], timeout=60)
        with tempfile.TemporaryDirectory() as td:
            tmp_db = Path(td) / "ret.sqlite"
            tmp_in = Path(td) / "sample_cands.jsonl"
            sample_rows = [
                {
                    "memory_id": f"probe-{i:02d}",
                    "kind": "falsified_branch" if i < 3 else "decision",
                    "title": f"Subsistema alpha_{i:02d} beta_{i:02d} tope retentivo",
                    "text": f"Regla aislada para componente_x{i:02d} en modulo_y{i:02d} con parametro_z{i:02d} verificado.",
                    "source_ref": f"probe:{i}",
                    "session_ids": ["s1", "s2"],
                    "has_falsified_gate": True,
                    "discard_condition": f"Condicion de descarte {i}",
                    "t_valid": f"2026-12-{(i % 28) + 1:02d}T00:00:00Z",
                }
                for i in range(30)
            ]
            tmp_in.write_text("\n".join(json.dumps(r) for r in sample_rows) + "\n", encoding="utf-8")
            rc_ing, _ = _run_json_cmd([
                py, str(ROOT / "scripts" / "anti_funes_shadow.py"),
                "ingest", "--db", str(tmp_db), "--input", str(tmp_in), "--json",
            ], timeout=60)
            rc_rb, d_rb = _run_json_cmd([
                py, str(ROOT / "scripts" / "anti_funes_shadow.py"),
                "retentive-block", "--db", str(tmp_db), "--max-bytes", "2048", "--json",
            ], timeout=60)
            ret_bytes_val = int((d_rb or {}).get("bytes_utf8") or 0) if (rc_ing == 0 and rc_rb == 0 and "[-]" in str((d_rb or {}).get("block") or "")) else 9999
        diff_rc, diff_out, _ = _run_cmd_safe(
            ["git", "-C", str(ROOT), "diff", "--name-only", "HEAD", "--", "scripts/experience_memory.py"],
            cwd=ROOT, timeout=15,
        )
        if -124 in (rc_sd, rc_lm, rc_ing, rc_rb, diff_rc):
            ms = {"status": "not_measured", "reason": "timeout_expired"}
        else:
            ci95 = ((d_lm or {}).get("paired_comparison") or {}).get("ci95_b_minus_a") or [None, None]
            abs_acc = (((d_lm or {}).get("metrics") or {}).get("anti_funes") or {}).get("ABS_accuracy")
            ms = {
                "amac_p95_ms": (d_sd or {}).get("p95_ms_per_candidate") if rc_sd == 0 else None,
                "retentive_bytes": ret_bytes_val,
                "longmemeval_ci95_low_diff": ci95[0] if rc_lm == 0 else None,
                "abs_accuracy": abs_acc if rc_lm == 0 else None,
                "experience_memory_diff_empty": (diff_rc == 0 and diff_out.strip() == ""),
            }

    # 4) loop_checks (real S14 2-detector leak scan + real CSI ATIF test run when private files exist)
    loop_checks: dict[str, Any] | None = None
    has_s14 = (ROOT / "memory" / "review-decisions.jsonl").is_file() and (ROOT / "memory" / "experience-events.jsonl").is_file()
    has_csi = (ROOT / "tests" / "test_csi_atif_graduated.py").is_file()
    if has_s14 or has_csi:
        loop_checks = {}
        if has_s14:
            loop_checks.update(measure_s14_sensitive_leaks(repo_root=ROOT))
        if has_csi:
            loop_checks.update(measure_csi_carril_b(repo_root=ROOT))

    return {
        "generated_at": now_iso,
        "load_avg": load_avg,
        "load_avg_before": load_avg,
        "load_avg_after": load_avg,
        "host_idle": load_avg[0] <= 2.0,
        "loop_checks": loop_checks,
        "closeout_governance": cg,
        "model_performance": mp,
        "memory_shadow": ms,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_eval = sub.add_parser("evaluate", help="Evaluate migrations watch against longitudinal ledger")
    p_eval.add_argument("--spec", type=Path, default=WATCH_SPEC_DEFAULT)
    p_eval.add_argument("--ledger", type=Path, default=LEDGER_DEFAULT)
    p_eval.add_argument("--families", default="", help="Comma-separated metric_family filter")
    p_eval.add_argument("--output", type=Path, default=None, help="Atomic JSON output path")
    p_eval.add_argument("--json", action="store_true")

    p_rec = sub.add_parser("record", help="Append an existing benchmark JSON to the longitudinal ledger")
    p_rec.add_argument("--from-json", type=Path, required=True)
    p_rec.add_argument("--gold-json", type=Path, default=None)
    p_rec.add_argument("--atif-passed", action="store_true", help="Deprecated: marks declared_without_evidence (cannot produce healthy)")
    p_rec.add_argument("--ttl-passed", action="store_true")
    p_rec.add_argument("--ledger", type=Path, default=LEDGER_DEFAULT)

    p_v34 = sub.add_parser("collect-v34", help="Collect live 0-quota metrics for v3.3/v3.4/v3.5 migrations")
    p_v34.add_argument("--record", action="store_true", help="Append collected snapshot to longitudinal ledger")
    p_v34.add_argument("--ledger", type=Path, default=LEDGER_DEFAULT)
    p_v34.add_argument("--json", action="store_true")

    p_s14 = sub.add_parser("measure-s14", help="Measure S14 sensitive leaks across approved memories with 2 independent detectors")
    p_s14.add_argument("--since", default="2026-12-05T00:00:00Z")
    p_s14.add_argument("--memory-dir", type=Path, default=None)
    p_s14.add_argument("--json", action="store_true")

    p_csi = sub.add_parser("measure-csi", help="Measure CSI v2 ATIF / Carril B regressions by running tests")
    p_csi.add_argument("--test-path", type=Path, default=None)
    p_csi.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "measure-s14":
        res_s14 = measure_s14_sensitive_leaks(memory_dir=args.memory_dir, since_iso=args.since, repo_root=ROOT)
        print(json.dumps(res_s14, indent=2, ensure_ascii=False))
        return 1 if res_s14.get("s14_sensitive_leaks", 0) > 0 else 0
    if args.cmd == "measure-csi":
        res_csi = measure_csi_carril_b(test_path=args.test_path, repo_root=ROOT)
        print(json.dumps(res_csi, indent=2, ensure_ascii=False))
        return 0 if res_csi.get("atif_all_passed") else 1
    if args.cmd == "collect-v34":
        snap = collect_v34_snapshot()
        if args.record:
            rec = append_benchmark_record(snap, ledger_path=args.ledger)
            snap["recorded_at"] = rec["recorded_at"]
            snap["ledger"] = str(args.ledger)
        print(json.dumps(snap, indent=2, ensure_ascii=False))
        return 0
    if args.cmd == "record":
        report = json.loads(args.from_json.read_text(encoding="utf-8"))
        if args.gold_json and args.gold_json.is_file():
            raw = args.gold_json.read_text(encoding="utf-8")
            idx = raw.rfind("\n{")
            if idx == -1:
                idx = raw.find("{")
            gdata = json.loads(raw[idx:])
            report["gold_v5"] = gdata.get("summary", gdata)
        if args.ttl_passed:
            report["rag_cache_ttl_test_passed"] = True
        if args.atif_passed:
            # D2/A3.1: Never fabricate healthy loop_checks without measurement evidence.
            report["loop_checks"] = {
                "declared_without_evidence": True,
                "atif_all_passed": True,
                "csi_carril_b_regressions": 0,
                "s14_sensitive_leaks": 0,
            }
        rec = append_benchmark_record(report, ledger_path=args.ledger)
        print(json.dumps({"recorded_at": rec["recorded_at"], "host_idle": rec["host_idle"], "ledger": str(args.ledger)}, ensure_ascii=False))
        return 0

    fam_filter = {f.strip() for f in str(args.families).split(",") if f.strip()} or None
    out = evaluate_migrations_watch(watch_spec_path=args.spec, ledger_path=args.ledger, families=fam_filter)
    if args.output is not None:
        _atomic_write_json(args.output, out)
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        print(f"Migrations Watch: overall={out['overall_state']} | records={out.get('total_records', 0)} (idle={out.get('idle_records', 0)}, corrupt={out.get('corrupt_lines', 0)})")
        for m in out.get("migrations") or []:
            print(f"  [{m['state']}] {m['id']}: {m['reason']}")
    if out.get("status") in {"missing_spec", "invalid_spec", "invalid_families"}:
        return 2
    return 1 if out["overall_state"] == "rollback_candidate" else 0


if __name__ == "__main__":
    raise SystemExit(main())
