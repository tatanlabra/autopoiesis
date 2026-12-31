"""Tests falsados para Ola 3B Shadow: anti_funes_shadow.py y evaluate_longmemeval_penta.py (F3 / A3).

Verifica:
- Compuerta 0-LLM A-MAC 4 señales (T, N, C, R) con latencia p95 < 65 ms.
- SQLite bi-temporal sin DELETE físico (consultas vigentes vs as_of históricas).
- Regla de eigen-lecciones (Von Foerster: >=2 sesiones o 1 post-mortem con gate + discard_condition).
- Bloque retentivo-protentivo estrictamente <= 2.048 bytes UTF-8 con ramas descartadas [-].
- Evaluador LongMemEval-Penta (KU + ABS negativos + MR) con SE pareado-clusterizado Miller 2024.
- Frontera inviolable S14: scripts/experience_memory.py sin diff.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHADOW_SCRIPT = ROOT / "scripts" / "anti_funes_shadow.py"
EVAL_SCRIPT = ROOT / "scripts" / "evaluate_longmemeval_penta.py"
CASES_PATH = ROOT / "evals" / "longmemeval-penta" / "v1" / "cases.jsonl"


def _run(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        text=True,
        capture_output=True,
        check=False,
    )


def test_amac_four_signal_gate_admits_high_signal_rejects_duplicates_under_65ms(tmp_path: Path) -> None:
    """Falla 10/10: A-MAC 0-LLM admite decisión con procedencia, rechaza duplicado/ruido y corre en < 65 ms."""
    db = tmp_path / "shadow.sqlite"
    candidates = tmp_path / "cands.jsonl"
    candidates.write_text(
        "\n".join(
            [
                json.dumps({
                    "memory_id": "m-dec-1",
                    "kind": "invariant",
                    "title": "Usar command rm -f por alias zsh -i",
                    "text": "En zsh cp mv rm estan aliaseados a -i y cuelgan sin TTY; usar command rm -f en automatizacion.",
                    "source_ref": "AGENTS.md:112",
                    "session_ids": ["s1", "s2"],
                    "has_falsified_gate": True,
                    "discard_condition": "Descartar solo si ~/.config/zsh/aliases.zsh elimina los alias -i.",
                    "t_valid": "2026-08-09T00:00:00Z",
                }),
                json.dumps({
                    "memory_id": "m-dup-1",
                    "kind": "invariant",
                    "title": "Usar command rm -f por alias zsh -i copia",
                    "text": "En zsh cp mv rm estan aliaseados a -i y cuelgan sin TTY; usar command rm -f en automatizacion.",
                    "source_ref": "AGENTS.md:112",
                    "session_ids": ["s1", "s2"],
                    "has_falsified_gate": True,
                    "discard_condition": "Descartar solo si aliases.zsh cambia.",
                    "t_valid": "2026-08-10T00:00:00Z",
                }),
                json.dumps({
                    "memory_id": "m-noise-1",
                    "kind": "transient_note",
                    "title": "Nota pasajera",
                    "text": "ok revisado",
                    "source_ref": "",
                    "session_ids": ["s9"],
                    "has_falsified_gate": False,
                    "discard_condition": "",
                    "t_valid": "2026-12-29T00:00:00Z",
                }),
            ]
        ) + "\n",
        encoding="utf-8",
    )
    t0 = time.perf_counter()
    proc = _run(SHADOW_SCRIPT, "ingest", "--db", str(db), "--input", str(candidates), "--json")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    assert data["admitted"] == 1
    assert data["rejected"] == 2
    assert data["p95_ms_per_candidate"] < 65.0
    assert elapsed_ms < 2000.0
    by_id = {d["memory_id"]: d for d in data["decisions"]}
    assert by_id["m-dec-1"]["decision"] == "ADMIT"
    assert by_id["m-dup-1"]["decision"] == "REJECT"
    assert by_id["m-dup-1"]["reason"] == "low_novelty_duplicate"
    assert by_id["m-noise-1"]["decision"] == "REJECT"


def test_bitemporal_supersede_never_deletes_and_supports_as_of_vs_current(tmp_path: Path) -> None:
    """Falla 10/10: actualización bi-temporal invalida v1 sin DELETE; query vigente devuelve v2 y as_of devuelve v1."""
    db = tmp_path / "bitemporal.sqlite"
    batch1 = tmp_path / "b1.jsonl"
    batch1.write_text(
        json.dumps({
            "memory_id": "mcp-quota-v1",
            "kind": "decision",
            "title": "Cuota via MCP ai-quota",
            "text": "Consultar cuota de modelos mediante el servidor MCP ai-quota.",
            "source_ref": "docs/old.md",
            "session_ids": ["s1", "s2"],
            "has_falsified_gate": True,
            "discard_condition": "Si se da de baja ai-quota.",
            "t_valid": "2026-07-01T00:00:00Z",
        }) + "\n",
        encoding="utf-8",
    )
    assert _run(SHADOW_SCRIPT, "ingest", "--db", str(db), "--input", str(batch1), "--json").returncode == 0

    batch2 = tmp_path / "b2.jsonl"
    batch2.write_text(
        json.dumps({
            "memory_id": "mcp-quota-v2",
            "kind": "decision",
            "title": "Cuota via quota_status.sh",
            "text": "El servidor MCP ai-quota fue dado de baja el 2026-08-09; usar scripts/quota_status.sh.",
            "source_ref": "AGENTS.md:54",
            "session_ids": ["s3", "s4"],
            "has_falsified_gate": True,
            "discard_condition": "Si se reemplaza quota_status.sh por otro monitor.",
            "t_valid": "2026-08-09T00:00:00Z",
            "supersedes_id": "mcp-quota-v1",
        }) + "\n",
        encoding="utf-8",
    )
    r2 = _run(SHADOW_SCRIPT, "ingest", "--db", str(db), "--input", str(batch2), "--json")
    assert r2.returncode == 0, r2.stdout + r2.stderr

    # Consulta vigente: solo v2
    q_now = _run(SHADOW_SCRIPT, "query", "--db", str(db), "--query", "consultar cuota modelos ai-quota", "--json")
    assert q_now.returncode == 0, q_now.stdout + q_now.stderr
    hits_now = json.loads(q_now.stdout)["hits"]
    assert [h["memory_id"] for h in hits_now] == ["mcp-quota-v2"]

    # Consulta histórica as_of 2026-07-15: devuelve v1 (prueba que nunca hubo DELETE físico)
    q_past = _run(
        SHADOW_SCRIPT, "query", "--db", str(db),
        "--query", "consultar cuota modelos ai-quota",
        "--as-of", "2026-07-15T00:00:00Z", "--json",
    )
    assert q_past.returncode == 0, q_past.stdout + q_past.stderr
    hits_past = json.loads(q_past.stdout)["hits"]
    assert [h["memory_id"] for h in hits_past] == ["mcp-quota-v1"]


def test_eigen_lesson_promotion_requires_recurrence_or_gate_and_discard_condition(tmp_path: Path) -> None:
    """Falla 9/10: anécdota de 1 sesión sin gate o sin condición de descarte NO se promueve a eigen-lección."""
    db = tmp_path / "eigen.sqlite"
    batch = tmp_path / "eigen.jsonl"
    batch.write_text(
        "\n".join(
            [
                json.dumps({
                    "memory_id": "anecdote-1",
                    "kind": "decision",
                    "title": "Observación única sin gate",
                    "text": "Una sola corrida lenta de prueba sin gate ni repetición en otras sesiones.",
                    "source_ref": "log:1",
                    "session_ids": ["s1"],
                    "has_falsified_gate": False,
                    "discard_condition": "Si se desmiente.",
                    "t_valid": "2026-12-20T00:00:00Z",
                }),
                json.dumps({
                    "memory_id": "no-discard-1",
                    "kind": "post_mortem",
                    "title": "Post-mortem sin condición de descarte",
                    "text": "Regla dogmática sin condición explícita de descarte pese a tener dos sesiones.",
                    "source_ref": "log:2",
                    "session_ids": ["s1", "s2"],
                    "has_falsified_gate": True,
                    "discard_condition": "",
                    "t_valid": "2026-12-21T00:00:00Z",
                }),
                json.dumps({
                    "memory_id": "eigen-valid-1",
                    "kind": "post_mortem",
                    "title": "Bloqueo PYTEST_CURRENT_TEST en telemetría",
                    "text": "Bloquear escrituras a model-performance.jsonl bajo PYTEST_CURRENT_TEST evita contaminación.",
                    "source_ref": "scripts/codex_exec_mcp.py:176",
                    "session_ids": ["s7"],
                    "has_falsified_gate": True,
                    "discard_condition": "Si los tests pasan a usar exclusivamente tmp_path aislado por contrato.",
                    "t_valid": "2026-12-29T00:00:00Z",
                }),
            ]
        ) + "\n",
        encoding="utf-8",
    )
    proc = _run(SHADOW_SCRIPT, "ingest", "--db", str(db), "--input", str(batch), "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    by_id = {d["memory_id"]: d for d in json.loads(proc.stdout)["decisions"]}
    assert by_id["anecdote-1"]["eigen_status"] == "staging_only"
    assert by_id["no-discard-1"]["eigen_status"] == "staging_only"
    assert by_id["eigen-valid-1"]["eigen_status"] == "eigen_promoted"


def test_retentive_block_stays_under_2048_bytes_and_retains_falsified_branches(tmp_path: Path) -> None:
    """Falla 9/10: bloque retentivo-protentivo <= 2.048 bytes UTF-8 conservando ramas falsadas [-]."""
    db = tmp_path / "ret.sqlite"
    rows = [
        {
            "memory_id": f"m-{i:02d}",
            "kind": "falsified_branch" if i < 3 else "decision",
            "title": f"Item {i:02d} con descripción extensa para presionar el presupuesto de bytes del bloque",
            "text": f"Contenido detallado y único número {i:02d} sobre arquitectura {i * 17} con evidencia verificada.",
            "source_ref": f"doc:{i}",
            "session_ids": ["s1", "s2"],
            "has_falsified_gate": True,
            "discard_condition": f"Condición {i}",
            "t_valid": f"2026-12-{(i % 28) + 1:02d}T00:00:00Z",
        }
        for i in range(40)
    ]
    batch = tmp_path / "many.jsonl"
    batch.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert _run(SHADOW_SCRIPT, "ingest", "--db", str(db), "--input", str(batch), "--json").returncode == 0

    blk = _run(SHADOW_SCRIPT, "retentive-block", "--db", str(db), "--max-bytes", "2048", "--json")
    assert blk.returncode == 0, blk.stdout + blk.stderr
    data = json.loads(blk.stdout)
    assert data["bytes_utf8"] <= 2048
    assert "[-]" in data["block"]


def test_longmemeval_penta_paired_eval_covers_ku_abs_mr_and_beats_accumulative_baseline() -> None:
    """Falla 10/10: banco LongMemEval-Penta >=45 casos con KU+ABS+MR y mejora significativa en KU y ABS."""
    proc = _run(EVAL_SCRIPT, "--cases", str(CASES_PATH), "--require-abs-stratum", "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    assert data["total_cases"] >= 45
    assert data["by_stratum_counts"]["KU"] >= 15
    assert data["by_stratum_counts"]["ABS"] >= 15
    assert data["by_stratum_counts"]["MR"] >= 15
    assert data["paired_comparison"]["n_clusters"] >= 6
    assert data["paired_comparison"]["mean_diff_b_minus_a"] > 0.0
    assert data["paired_comparison"]["ci95_b_minus_a"][0] > 0.0
    assert data["metrics"]["anti_funes"]["ABS_accuracy"] >= 0.85
    assert data["metrics"]["anti_funes"]["MR_accuracy"] >= 0.85
    assert data["metrics"]["anti_funes"]["KU_accuracy"] > data["metrics"]["baseline_funes"]["KU_accuracy"]


def test_s14_freeze_invariant_experience_memory_untouched() -> None:
    """Falla 10/10: experience_memory.py debe permanecer con diff vacío durante Ola 3B Shadow."""
    diff = subprocess.run(
        ["git", "-C", str(ROOT), "diff", "--name-only", "HEAD", "--", "scripts/experience_memory.py"],
        text=True, capture_output=True, check=False,
    )
    assert diff.returncode == 0
    assert diff.stdout.strip() == "", f"INV-S14-FREEZE violado: {diff.stdout}"


def test_bitemporal_supersedes_preserves_prior_tx_knowledge(tmp_path: Path) -> None:
    """Falla 10/10 (contraejemplo Codex P1): invalidar por supersedes_id NO debe borrar la vista histórica as_of_tx."""
    db = tmp_path / "bitemp_sup.sqlite"
    batch1 = tmp_path / "b1.jsonl"
    batch1.write_text(
        json.dumps({
            "memory_id": "old",
            "kind": "decision",
            "title": "Cache TTL v1",
            "text": "Decision vigente en T1: usar TTL de cinco minutos para cuota.",
            "source_ref": "doc:1",
            "t_valid": "2026-01-01T00:00:00Z",
            "t_created": "2026-01-01T00:00:00Z",
        }) + "\n",
        encoding="utf-8",
    )
    assert _run(SHADOW_SCRIPT, "ingest", "--db", str(db), "--input", str(batch1), "--json").returncode == 0
    # Antes de T2, conociendo hasta T1, para T2 el sistema creía que 'old' seguía vigente
    before = json.loads(
        _run(
            SHADOW_SCRIPT, "query", "--db", str(db),
            "--query", "TTL cuota minutos",
            "--as-of", "2026-02-01T00:00:00Z",
            "--as-of-tx", "2026-01-15T00:00:00Z",
            "--json",
        ).stdout
    )
    assert [h["memory_id"] for h in before["hits"]] == ["old"]

    batch2 = tmp_path / "b2.jsonl"
    batch2.write_text(
        json.dumps({
            "memory_id": "new",
            "kind": "decision",
            "title": "Cache TTL v2",
            "text": "Decision vigente desde T2: usar TTL adaptativo de quince minutos para cuota.",
            "source_ref": "doc:2",
            "t_valid": "2026-02-01T00:00:00Z",
            "t_created": "2026-02-01T00:00:00Z",
            "supersedes_id": "old",
        }) + "\n",
        encoding="utf-8",
    )
    assert _run(SHADOW_SCRIPT, "ingest", "--db", str(db), "--input", str(batch2), "--json").returncode == 0

    # Tras ingerir 'new' en T2, preguntar qué sabía el sistema en T1 sobre T2 DEBE seguir devolviendo ['old']
    hist_tx = json.loads(
        _run(
            SHADOW_SCRIPT, "query", "--db", str(db),
            "--query", "TTL cuota minutos",
            "--as-of", "2026-02-01T00:00:00Z",
            "--as-of-tx", "2026-01-15T00:00:00Z",
            "--json",
        ).stdout
    )
    assert [h["memory_id"] for h in hist_tx["hits"]] == ["old"]

    # Preguntar qué sabe el sistema en T2 sobre T2 DEBE devolver ['new'] y NO 'old'
    cur_tx = json.loads(
        _run(
            SHADOW_SCRIPT, "query", "--db", str(db),
            "--query", "TTL cuota minutos",
            "--as-of", "2026-02-01T00:00:00Z",
            "--as-of-tx", "2026-02-02T00:00:00Z",
            "--json",
        ).stdout
    )
    assert [h["memory_id"] for h in cur_tx["hits"]] == ["new"]


def test_bitemporal_tx_axis_append_only_collision_and_hard_2048_cap(tmp_path: Path) -> None:
    """Falla 10/10 (hallazgos Codex HIGH/MED): colisión de memory_id no borra historial, as_of_tx funciona y >2048 B falla."""
    import sqlite3

    db = tmp_path / "tx.sqlite"
    b1 = tmp_path / "b1.jsonl"
    b1.write_text(
        json.dumps({
            "memory_id": "rule-x",
            "kind": "decision",
            "title": "Regla X",
            "text": "Regla X configurada inicialmente en modo alpha por error de registro.",
            "source_ref": "doc:tx1",
            "session_ids": ["s1", "s2"],
            "has_falsified_gate": True,
            "discard_condition": "Si se corrige.",
            "t_valid": "2026-10-01T00:00:00Z",
            "t_created": "2026-10-01T10:00:00Z",
        }) + "\n",
        encoding="utf-8",
    )
    assert _run(SHADOW_SCRIPT, "ingest", "--db", str(db), "--input", str(b1), "--json").returncode == 0

    # Corrección retroactiva en eje de transacción (t_created posterior, mismo t_valid)
    c_proc = _run(
        SHADOW_SCRIPT, "correct-tx",
        "--db", str(db),
        "--memory-id", "rule-x",
        "--text", "Regla X corregida retroactivamente a modo beta en eje de transaccion.",
        "--t-created", "2026-10-05T10:00:00Z",
        "--json",
    )
    assert c_proc.returncode == 0, c_proc.stdout + c_proc.stderr
    assert json.loads(c_proc.stdout)["total_versions"] == 2

    # Verificar físicamente en SQLite que ambas versiones existen (cero INSERT OR REPLACE destructivo)
    conn = sqlite3.connect(str(db))
    count = conn.execute("SELECT COUNT(*) FROM memories WHERE memory_id = 'rule-x'").fetchone()[0]
    conn.close()
    assert count == 2

    # Consulta antes de la corrección (as_of_tx=2026-10-02) devuelve 'alpha'
    q_before = _run(
        SHADOW_SCRIPT, "query", "--db", str(db),
        "--query", "Regla X configurada modo",
        "--as-of", "2026-10-03T00:00:00Z",
        "--as-of-tx", "2026-10-02T00:00:00Z",
        "--json",
    )
    assert q_before.returncode == 0, q_before.stdout + q_before.stderr
    hits_before = json.loads(q_before.stdout)["hits"]
    assert len(hits_before) == 1 and "alpha" in hits_before[0]["text"]

    # Consulta vigente devuelve 'beta'
    q_now = _run(SHADOW_SCRIPT, "query", "--db", str(db), "--query", "Regla X modo beta", "--json")
    assert q_now.returncode == 0, q_now.stdout + q_now.stderr
    hits_now = json.loads(q_now.stdout)["hits"]
    assert len(hits_now) == 1 and "beta" in hits_now[0]["text"]

    # Tope duro 2.048 B: >2048 debe fallar con exit != 0
    bad_blk = _run(SHADOW_SCRIPT, "retentive-block", "--db", str(db), "--max-bytes", "4096", "--json")
    assert bad_blk.returncode != 0
