#!/usr/bin/env python3
"""Motor analitico DuckDB en memoria para penta-agent (sin archivo .duckdb persistente).

Carga las 8 fuentes JSONL (+ rotaciones mensuales .jsonl.YYYYMM.gz) archivo por archivo
DENTRO de LOCK_SH, proyectando cada archivo directamente en la tabla tipada destino
(evitando conflictos de tipo entre rotaciones o archivos corruptos, y preservando la
paridad exacta con telemetry_provenance.py por archivo), con zona horaria UTC y sandbox
SQL sellado (enable_external_access=false, lock_configuration=true).
"""

from __future__ import annotations

import argparse
try:
    import fcntl
except ImportError:  # Windows native (no POSIX fcntl)
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]
import gzip
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import duckdb

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VIEWS_SQL = ROOT / "specs" / "telemetry-views.sql"
MEMORY_LIMIT_RE = re.compile(r"^[1-9][0-9]{0,4}(?:KB|MB|GB)$")


def list_canonical_source_files(memory_dir: Path, stem: str) -> tuple[list[Path], list[str]]:
    """Enumera exclusivamente archivos regulares no-symlink: stem.YYYYMM.gz y stem."""
    files: list[Path] = []
    skipped: list[str] = []
    if not memory_dir.is_dir():
        return files, skipped

    pattern = re.compile(rf"^{re.escape(stem)}\.[0-9]{{6}}\.gz$")
    for entry in sorted(memory_dir.iterdir(), key=lambda p: p.name):
        if entry.name == stem:
            continue
        if pattern.match(entry.name):
            if entry.is_symlink() or not entry.is_file():
                skipped.append(entry.name)
                continue
            try:
                if entry.stat().st_size > 0:
                    files.append(entry)
            except OSError:
                skipped.append(entry.name)

    live = memory_dir / stem
    if live.exists() or live.is_symlink():
        if live.is_symlink() or not live.is_file():
            skipped.append(live.name)
        else:
            try:
                if live.stat().st_size > 0:
                    files.append(live)
            except OSError:
                skipped.append(live.name)

    return files, skipped


def _load_corrupt_file_in_memory(
    con: duckdb.DuckDBPyConnection,
    path: Path,
    is_arch: bool,
    tmp_part: str,
) -> tuple[int, int]:
    """Recupera filas validas de un archivo con corrupcion 100 % en memoria (0 archivos en /tmp)."""
    opener = gzip.open if is_arch else open
    valid_objs: list[dict[str, Any]] = []
    corrupt = 0
    with opener(path, "rt", encoding="utf-8", errors="strict") as fh:
        for raw_l in fh:
            if not raw_l.strip():
                continue
            try:
                obj = json.loads(raw_l)
                if isinstance(obj, dict):
                    valid_objs.append(obj)
                else:
                    corrupt += 1
            except json.JSONDecodeError:
                corrupt += 1

    if not valid_objs:
        return 0, corrupt

    all_keys = sorted({k for d in valid_objs for k in d.keys()})
    con.execute(f"CREATE TEMP TABLE _inmem_{tmp_part} (payload JSON, _is_archived BOOLEAN)")
    con.executemany(
        f"INSERT INTO _inmem_{tmp_part} VALUES (?, ?)",
        [(json.dumps(obj, ensure_ascii=False), is_arch) for obj in valid_objs],
    )
    proj = ", ".join(
        f"json_extract(payload, '$.\"{k.replace(chr(34), '')}\"') AS \"{k.replace(chr(34), '')}\""
        for k in all_keys
    )
    con.execute(f"CREATE TEMP TABLE {tmp_part} AS SELECT {proj}, _is_archived FROM _inmem_{tmp_part}")
    con.execute(f"DROP TABLE _inmem_{tmp_part};")
    return len(valid_objs), corrupt


def _raw_cols(con: duckdb.DuckDBPyConnection, table: str) -> set[str]:
    return {
        r[0]
        for r in con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
            [table],
        ).fetchall()
    }


def _str_expr(cols: set[str], name: str) -> str:
    if name not in cols:
        return "CAST(NULL AS VARCHAR)"
    q = f'"{name}"'
    return (
        f"CASE WHEN {q} IS NULL THEN NULL "
        f"WHEN typeof({q}) = 'JSON' THEN json_extract_string({q}, '$') "
        f"ELSE TRY_CAST({q} AS VARCHAR) END"
    )


def _num_expr(cols: set[str], name: str, cast_type: str) -> str:
    if name not in cols:
        return f"CAST(NULL AS {cast_type})"
    q = f'"{name}"'
    return (
        f"CASE WHEN {q} IS NULL THEN NULL "
        f"WHEN typeof({q}) = 'JSON' THEN TRY_CAST(json_extract_string({q}, '$') AS {cast_type}) "
        f"ELSE TRY_CAST({q} AS {cast_type}) END"
    )


def _bool_expr(cols: set[str], name: str) -> str:
    if name not in cols:
        return "CAST(NULL AS BOOLEAN)"
    q = f'"{name}"'
    return (
        f"CASE WHEN {q} IS NULL THEN NULL "
        f"WHEN typeof({q}) = 'BOOLEAN' THEN {q} "
        f"WHEN typeof({q}) = 'JSON' AND json_type({q}) = 'BOOLEAN' THEN CAST({q} AS BOOLEAN) "
        f"ELSE TRY_CAST({q} AS BOOLEAN) END"
    )


def _is_operational_sql(cols: set[str]) -> str:
    """Paridad total (sin NULLs) con scripts/telemetry_provenance.py::is_synthetic_evaluation_event."""
    checks: list[str] = []
    if "operational_usage" in cols:
        checks.append(
            "COALESCE("
            "(typeof(operational_usage) = 'BOOLEAN' AND TRY_CAST(operational_usage AS BOOLEAN) = FALSE) "
            "OR (typeof(operational_usage) = 'JSON' AND json_type(operational_usage) = 'BOOLEAN' AND CAST(operational_usage AS VARCHAR) = 'false'), "
            "FALSE)"
        )
    if "measurement_kind" in cols:
        mk = _str_expr(cols, "measurement_kind")
        checks.append(f"COALESCE(LOWER(TRIM({mk})) LIKE 'synthetic%', FALSE)")
    if "source" in cols:
        src = _str_expr(cols, "source")
        checks.append(f"COALESCE(LOWER(TRIM({src})) = 'eval_harness', FALSE)")
    if "event_type" in cols:
        et = _str_expr(cols, "event_type")
        checks.append(f"COALESCE(LOWER(TRIM({et})) LIKE 'eval_harness%', FALSE)")
    if "metadata" in cols:
        mj = "CASE WHEN metadata IS NULL THEN NULL WHEN typeof(metadata) = 'JSON' THEN metadata ELSE to_json(metadata) END"
        checks.append(
            f"COALESCE(json_type({mj}) = 'OBJECT' AND ("
            f"COALESCE(LOWER(TRIM(json_extract_string({mj}, '$.source'))) = 'eval_harness', FALSE) "
            f"OR COALESCE(LOWER(TRIM(json_extract_string({mj}, '$.measurement_kind'))) LIKE 'synthetic%', FALSE) "
            f"OR COALESCE(json_type(json_extract({mj}, '$.operational_usage')) = 'BOOLEAN' AND CAST(json_extract({mj}, '$.operational_usage') AS VARCHAR) = 'false', FALSE)"
            f"), FALSE)"
        )
    if not checks:
        return "TRUE"
    return f"NOT ({' OR '.join(checks)})"


def _ingest_source_per_file(
    con: duckdb.DuckDBPyConnection,
    memory_dir: Path,
    stem: str,
    target_table: str,
    ts_col: str,
    projector: Callable[[duckdb.DuckDBPyConnection, str, set[str]], None],
    *,
    lock_name: str | None = None,
) -> dict[str, Any]:
    """Enumera y proyecta cada archivo canonico DENTRO de LOCK_SH directo a target_table.

    Proyectar archivo por archivo evita cualquier conflicto de tipos (JSON vs tipado,
    booleano vs VARCHAR) entre rotaciones mensuales o archivos con lineas corruptas.
    """
    files_read = 0
    files_unreadable = 0
    files_skipped = 0
    corrupt_lines = 0
    lock_failed = False

    lock_file = memory_dir / (lock_name or f".{stem}.lock")
    lock_fd: int | None = None
    if memory_dir.is_dir():
        try:
            open_flags = os.O_CREAT | (os.O_RDONLY if fcntl is not None else os.O_RDWR)
            lock_fd = os.open(str(lock_file), open_flags, 0o600)
            if fcntl is not None:
                fcntl.flock(lock_fd, fcntl.LOCK_SH)
            elif msvcrt is not None:
                deadline = time.monotonic() + 0.25
                while True:
                    try:
                        os.lseek(lock_fd, 0, os.SEEK_SET)
                        msvcrt.locking(lock_fd, msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.01)
        except OSError:
            lock_failed = True
            if lock_fd is not None:
                os.close(lock_fd)
                lock_fd = None

    try:
        files, skipped = list_canonical_source_files(memory_dir, stem)
        files_skipped = len(skipped)
        for idx, path in enumerate(files):
            is_arch = path.suffix == ".gz"
            tmp_part = f"_part_{target_table}_{idx}"
            try:
                sql_strict = (
                    f"SELECT *, {'TRUE' if is_arch else 'FALSE'} AS _is_archived "
                    f"FROM read_json(?, format='newline_delimited', auto_detect=true, "
                    f"union_by_name=true, ignore_errors=false, sample_size=-1)"
                )
                try:
                    con.execute(f"CREATE TEMP TABLE {tmp_part} AS {sql_strict}", [str(path)])
                except duckdb.InvalidInputException:
                    loaded_n, corrupt_n = _load_corrupt_file_in_memory(con, path, is_arch, tmp_part)
                    corrupt_lines += corrupt_n
                    if loaded_n == 0:
                        files_read += 1
                        continue
                cols = _raw_cols(con, tmp_part)
                projector(con, tmp_part, cols)
                con.execute(f"DROP TABLE IF EXISTS {tmp_part};")
                files_read += 1
            except (duckdb.Error, OSError, EOFError, UnicodeDecodeError, gzip.BadGzipFile):
                files_unreadable += 1
                con.execute(f"DROP TABLE IF EXISTS {tmp_part};")
                continue
    finally:
        if lock_fd is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                elif msvcrt is not None:
                    os.lseek(lock_fd, 0, os.SEEK_SET)
                    msvcrt.locking(lock_fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            os.close(lock_fd)

    rows_loaded = int(con.execute(f"SELECT COUNT(*) FROM {target_table}").fetchone()[0])
    bounds = con.execute(
        f"SELECT MIN({ts_col}), MAX({ts_col}) FROM {target_table} "
        f"WHERE {ts_col} IS NOT NULL AND TRIM({ts_col}) <> ''"
    ).fetchone()
    return {
        "source": stem,
        "files_read": files_read,
        "files_unreadable": files_unreadable,
        "files_skipped": files_skipped,
        "rows_loaded": rows_loaded,
        "corrupt_lines": corrupt_lines,
        "min_timestamp": bounds[0] if bounds else None,
        "max_timestamp": bounds[1] if bounds else None,
        "degraded": (corrupt_lines > 0 or files_unreadable > 0 or lock_failed),
    }


def open_telemetry_connection(
    root: Path = ROOT,
    *,
    views_sql_path: Path = DEFAULT_VIEWS_SQL,
    memory_limit: str = "256MB",
) -> tuple[duckdb.DuckDBPyConnection, dict[str, Any]]:
    """Crea conexion DuckDB :memory:, materializa tablas tipadas en UTC y sella el sandbox."""
    if not MEMORY_LIMIT_RE.fullmatch(memory_limit):
        raise ValueError(f"memory_limit invalido: {memory_limit!r}")

    t0 = time.perf_counter()
    memory_dir = root / "memory"
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC';")
    con.execute("SET temp_directory = '';")
    con.execute("SET autoload_known_extensions = false;")
    con.execute("SET autoinstall_known_extensions = false;")
    con.execute(f"SET memory_limit = '{memory_limit}';")
    con.execute("SET threads = 4;")

    con.execute("""
        CREATE TABLE experience_events (
            event_id VARCHAR,
            event_type VARCHAR,
            timestamp VARCHAR,
            timestamp_known BOOLEAN,
            agent VARCHAR,
            provider VARCHAR,
            model VARCHAR,
            role VARCHAR,
            tool_name VARCHAR,
            strategy_key VARCHAR,
            command_signature VARCHAR,
            status VARCHAR,
            exit_code INTEGER,
            error_class VARCHAR,
            tool_duration_ms INTEGER,
            repo_scope VARCHAR,
            source VARCHAR,
            is_operational BOOLEAN,
            is_archived BOOLEAN
        );
        CREATE TABLE tool_telemetry (
            event_id VARCHAR,
            timestamp VARCHAR,
            timestamp_known BOOLEAN,
            agent VARCHAR,
            provider VARCHAR,
            tool_name VARCHAR,
            strategy_key VARCHAR,
            command_signature VARCHAR,
            status VARCHAR,
            exit_code INTEGER,
            tool_duration_ms INTEGER,
            repo_scope VARCHAR,
            source VARCHAR,
            secret_detected BOOLEAN,
            is_operational BOOLEAN,
            is_archived BOOLEAN
        );
        CREATE TABLE gate_timings (
            timestamp VARCHAR,
            timestamp_known BOOLEAN,
            name VARCHAR,
            phase VARCHAR,
            result VARCHAR,
            exit_code INTEGER,
            ms INTEGER,
            run_dir VARCHAR
        );
        CREATE TABLE interaction_metrics (
            timestamp VARCHAR,
            timestamp_known BOOLEAN,
            agent VARCHAR,
            provider VARCHAR,
            model VARCHAR,
            metric_type VARCHAR,
            outcome VARCHAR,
            latency_ms DOUBLE,
            qdrant_hits INTEGER,
            context_hits INTEGER,
            top_score DOUBLE,
            rag_degraded BOOLEAN,
            source VARCHAR,
            is_operational BOOLEAN,
            is_archived BOOLEAN
        );
        CREATE TABLE retrieval_metrics (
            timestamp VARCHAR,
            timestamp_known BOOLEAN,
            model VARCHAR,
            recall_at_5 DOUBLE,
            ndcg_at_5 DOUBLE,
            mrr DOUBLE,
            precision_at_5 DOUBLE,
            failed_cases INTEGER,
            context_points INTEGER
        );
        CREATE TABLE longitudinal_benchmarks (
            recorded_at VARCHAR,
            schema_version INTEGER,
            host_idle BOOLEAN,
            load_avg_1m DOUBLE,
            capa1_steady_ms DOUBLE,
            capa1_rag_rows_p50_ms DOUBLE,
            capa3_speedup_median DOUBLE,
            capa3_speedup_ci95_low DOUBLE,
            capa3_speedup_ci95_high DOUBLE,
            capa3_parity_all BOOLEAN,
            gold_recall_at_5 DOUBLE,
            gold_ndcg_at_5 DOUBLE,
            gold_neg_abstention DOUBLE,
            rag_cache_ttl_test_passed BOOLEAN
        );
        CREATE TABLE model_performance (
            timestamp VARCHAR,
            timestamp_known BOOLEAN,
            provider VARCHAR,
            model VARCHAR,
            role VARCHAR,
            skill VARCHAR,
            status VARCHAR,
            latency_ms DOUBLE,
            error_type VARCHAR,
            is_operational BOOLEAN,
            is_archived BOOLEAN
        );
        CREATE TABLE dashboard_history (
            generated_at VARCHAR,
            timestamp_known BOOLEAN,
            overall_status VARCHAR,
            score_pct DOUBLE,
            not_green_count INTEGER,
            is_archived BOOLEAN
        );
        CREATE TABLE source_health (
            source VARCHAR,
            files_read INTEGER,
            files_unreadable INTEGER,
            files_skipped INTEGER,
            rows_loaded INTEGER,
            corrupt_lines INTEGER,
            min_timestamp VARCHAR,
            max_timestamp VARCHAR,
            degraded BOOLEAN
        );
    """)

    health_list: list[dict[str, Any]] = []

    # 1. experience-events.jsonl (+ .gz)
    # Hash canonico sobre las 15 columnas proyectadas fijas (inmune a columnas extra/ausentes
    # entre rotaciones) + ocurrencia por archivo (_occ): preserva eventos del mismo segundo
    # y colapsa copias exactas entre .gz y vivo aunque difieran sus esquemas inferidos.
    def _proj_exp(c_con: duckdb.DuckDBPyConnection, tbl: str, c: set[str]) -> None:
        ts_e = _str_expr(c, "timestamp")
        et_e = _str_expr(c, "event_type")
        ag_e = _str_expr(c, "agent")
        pr_e = _str_expr(c, "provider")
        md_e = _str_expr(c, "model")
        rl_e = _str_expr(c, "role")
        tn_e = _str_expr(c, "tool_name")
        sk_e = _str_expr(c, "strategy_key")
        cs_e = _str_expr(c, "command_signature")
        st_e = _str_expr(c, "status")
        ec_e = _num_expr(c, "exit_code", "INTEGER")
        er_e = _str_expr(c, "error_class")
        du_e = f"COALESCE({_num_expr(c, 'tool_duration_ms', 'INTEGER')}, {_num_expr(c, 'latency_ms', 'INTEGER')})"
        rs_e = _str_expr(c, "repo_scope")
        sr_e = _str_expr(c, "source")
        ev_e = _str_expr(c, "event_id")
        op_e = _is_operational_sql(c)
        c_con.execute(f"""
            WITH projected AS (
                SELECT
                    {ev_e} AS _ev_id,
                    {et_e} AS _event_type,
                    {ts_e} AS _timestamp,
                    {ag_e} AS _agent,
                    {pr_e} AS _provider,
                    {md_e} AS _model,
                    {rl_e} AS _role,
                    {tn_e} AS _tool_name,
                    {sk_e} AS _strategy_key,
                    {cs_e} AS _command_signature,
                    {st_e} AS _status,
                    {ec_e} AS _exit_code,
                    {er_e} AS _error_class,
                    {du_e} AS _duration_ms,
                    {rs_e} AS _repo_scope,
                    {sr_e} AS _source,
                    ({op_e}) AS _is_operational,
                    _is_archived
                FROM {tbl}
            ),
            hashed AS (
                SELECT *,
                    sha256(
                        COALESCE(_timestamp, '') || '|' || COALESCE(_event_type, '') || '|' ||
                        COALESCE(_agent, '') || '|' || COALESCE(_provider, '') || '|' ||
                        COALESCE(_model, '') || '|' || COALESCE(_role, '') || '|' ||
                        COALESCE(_tool_name, '') || '|' || COALESCE(_strategy_key, '') || '|' ||
                        COALESCE(_command_signature, '') || '|' || COALESCE(_status, '') || '|' ||
                        COALESCE(CAST(_exit_code AS VARCHAR), '') || '|' || COALESCE(_error_class, '') || '|' ||
                        COALESCE(CAST(_duration_ms AS VARCHAR), '') || '|' || COALESCE(_repo_scope, '') || '|' ||
                        COALESCE(_source, '') || '|' || CASE WHEN _is_operational THEN '1' ELSE '0' END
                    ) AS _row_sha
                FROM projected
            ),
            numbered AS (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY _row_sha) AS _occ
                FROM hashed
            )
            INSERT INTO experience_events
            SELECT
                COALESCE(NULLIF(TRIM(_ev_id), ''), 'exp-' || SUBSTR(_row_sha, 1, 20) || '-' || CAST(_occ AS VARCHAR)),
                _event_type,
                _timestamp,
                (_timestamp IS NOT NULL AND TRIM(_timestamp) <> ''),
                _agent,
                _provider,
                _model,
                _role,
                _tool_name,
                _strategy_key,
                _command_signature,
                _status,
                _exit_code,
                _error_class,
                _duration_ms,
                _repo_scope,
                _source,
                _is_operational,
                _is_archived
            FROM numbered
        """)

    health_list.append(
        _ingest_source_per_file(con, memory_dir, "experience-events.jsonl", "experience_events", "timestamp", _proj_exp)
    )

    # 2. tool-telemetry.jsonl (+ .gz)
    def _proj_tt(c_con: duckdb.DuckDBPyConnection, tbl: str, c: set[str]) -> None:
        ts_e = _str_expr(c, "timestamp")
        ev_id = f"COALESCE(NULLIF(TRIM({_str_expr(c, 'event_id')}), ''), 'tt-' || CAST(ROW_NUMBER() OVER () AS VARCHAR))"
        c_con.execute(f"""
            INSERT INTO tool_telemetry
            SELECT
                {ev_id},
                {ts_e},
                ({ts_e} IS NOT NULL AND TRIM({ts_e}) <> ''),
                {_str_expr(c, 'agent')},
                {_str_expr(c, 'provider')},
                {_str_expr(c, 'tool_name')},
                {_str_expr(c, 'strategy_key')},
                {_str_expr(c, 'command_signature')},
                {_str_expr(c, 'status')},
                {_num_expr(c, 'exit_code', 'INTEGER')},
                {_num_expr(c, 'tool_duration_ms', 'INTEGER')},
                {_str_expr(c, 'repo_scope')},
                {_str_expr(c, 'source')},
                COALESCE({_bool_expr(c, 'secret_detected')}, FALSE),
                {_is_operational_sql(c)},
                _is_archived
            FROM {tbl}
        """)

    health_list.append(
        _ingest_source_per_file(con, memory_dir, "tool-telemetry.jsonl", "tool_telemetry", "timestamp", _proj_tt)
    )

    # 3. gate-timings.jsonl (comparte .gate-timings.lock)
    def _proj_gt(c_con: duckdb.DuckDBPyConnection, tbl: str, c: set[str]) -> None:
        ts_e = f"COALESCE({_str_expr(c, 'timestamp')}, {_str_expr(c, 'ts')})"
        c_con.execute(f"""
            INSERT INTO gate_timings
            SELECT
                {ts_e},
                ({ts_e} IS NOT NULL AND TRIM({ts_e}) <> ''),
                {_str_expr(c, 'name')},
                {_str_expr(c, 'phase')},
                {_str_expr(c, 'result')},
                {_num_expr(c, 'exit_code', 'INTEGER')},
                {_num_expr(c, 'ms', 'INTEGER')},
                {_str_expr(c, 'run_dir')}
            FROM {tbl}
        """)

    health_list.append(
        _ingest_source_per_file(
            con, memory_dir, "gate-timings.jsonl", "gate_timings", "timestamp", _proj_gt, lock_name=".gate-timings.lock"
        )
    )

    # 4. interaction-metrics.jsonl (+ .gz)
    def _proj_im(c_con: duckdb.DuckDBPyConnection, tbl: str, c: set[str]) -> None:
        ts_e = _str_expr(c, "timestamp")
        c_con.execute(f"""
            INSERT INTO interaction_metrics
            SELECT
                {ts_e},
                ({ts_e} IS NOT NULL AND TRIM({ts_e}) <> ''),
                {_str_expr(c, 'agent')},
                {_str_expr(c, 'provider')},
                {_str_expr(c, 'model')},
                {_str_expr(c, 'metric_type')},
                {_str_expr(c, 'outcome')},
                {_num_expr(c, 'latency_ms', 'DOUBLE')},
                {_num_expr(c, 'qdrant_hits', 'INTEGER')},
                {_num_expr(c, 'context_hits', 'INTEGER')},
                {_num_expr(c, 'top_score', 'DOUBLE')},
                {_bool_expr(c, 'rag_degraded')},
                {_str_expr(c, 'source')},
                {_is_operational_sql(c)},
                _is_archived
            FROM {tbl}
        """)

    health_list.append(
        _ingest_source_per_file(con, memory_dir, "interaction-metrics.jsonl", "interaction_metrics", "timestamp", _proj_im)
    )

    # 5. retrieval-metrics.jsonl
    def _proj_rm(c_con: duckdb.DuckDBPyConnection, tbl: str, c: set[str]) -> None:
        ts_e = _str_expr(c, "timestamp")
        c_con.execute(f"""
            INSERT INTO retrieval_metrics
            SELECT
                {ts_e},
                ({ts_e} IS NOT NULL AND TRIM({ts_e}) <> ''),
                {_str_expr(c, 'model')},
                {_num_expr(c, 'recall_at_5', 'DOUBLE')},
                {_num_expr(c, 'ndcg_at_5', 'DOUBLE')},
                {_num_expr(c, 'mrr', 'DOUBLE')},
                {_num_expr(c, 'precision_at_5', 'DOUBLE')},
                {_num_expr(c, 'failed_cases', 'INTEGER')},
                {_num_expr(c, 'context_points', 'INTEGER')}
            FROM {tbl}
        """)

    health_list.append(
        _ingest_source_per_file(con, memory_dir, "retrieval-metrics.jsonl", "retrieval_metrics", "timestamp", _proj_rm)
    )

    # 6. longitudinal-benchmarks.jsonl
    lb_files, lb_skipped = list_canonical_source_files(memory_dir, "longitudinal-benchmarks.jsonl")
    lb_corrupt = 0
    lb_unread = 0
    lb_rows: list[tuple[Any, ...]] = []
    for p in lb_files:
        try:
            for raw_l in p.read_text(encoding="utf-8").splitlines():
                if not raw_l.strip():
                    continue
                try:
                    d = json.loads(raw_l)
                except json.JSONDecodeError:
                    lb_corrupt += 1
                    continue
                if not isinstance(d, dict):
                    lb_corrupt += 1
                    continue
                la = d.get("load_avg") or d.get("load_avg_before") or []
                c1 = d.get("capa1") if isinstance(d.get("capa1"), dict) else {}
                c3 = d.get("capa3") if isinstance(d.get("capa3"), dict) else {}
                gv5 = d.get("gold_v5") if isinstance(d.get("gold_v5"), dict) else {}
                cis = c3.get("bootstrap_95ci_median_speedup") or []
                lb_rows.append((
                    d.get("recorded_at"),
                    d.get("schema_version"),
                    d.get("host_idle"),
                    float(la[0]) if isinstance(la, list) and la else None,
                    c1.get("steady_wall_ms") or c1.get("steady_wall_mean_ms"),
                    c1.get("rag_context_rows_p50_ms"),
                    c3.get("median_speedup"),
                    cis[0] if isinstance(cis, list) and len(cis) == 2 else None,
                    cis[1] if isinstance(cis, list) and len(cis) == 2 else None,
                    c3.get("exact_hit_parity_all"),
                    gv5.get("recall_at_5"),
                    gv5.get("ndcg_at_5"),
                    gv5.get("negative_abstention_rate"),
                    d.get("rag_cache_ttl_test_passed"),
                ))
        except OSError:
            lb_unread += 1
    if lb_rows:
        con.executemany("INSERT INTO longitudinal_benchmarks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", lb_rows)
    lb_bounds = con.execute(
        "SELECT MIN(recorded_at), MAX(recorded_at) FROM longitudinal_benchmarks WHERE recorded_at IS NOT NULL"
    ).fetchone()
    health_list.append({
        "source": "longitudinal-benchmarks.jsonl",
        "files_read": len(lb_files) - lb_unread,
        "files_unreadable": lb_unread,
        "files_skipped": len(lb_skipped),
        "rows_loaded": len(lb_rows),
        "corrupt_lines": lb_corrupt,
        "min_timestamp": lb_bounds[0] if lb_bounds else None,
        "max_timestamp": lb_bounds[1] if lb_bounds else None,
        "degraded": (lb_corrupt > 0 or lb_unread > 0),
    })

    # 7. model-performance.jsonl (+ .gz)
    def _proj_mp(c_con: duckdb.DuckDBPyConnection, tbl: str, c: set[str]) -> None:
        ts_e = _str_expr(c, "timestamp")
        c_con.execute(f"""
            INSERT INTO model_performance
            SELECT
                {ts_e},
                ({ts_e} IS NOT NULL AND TRIM({ts_e}) <> ''),
                {_str_expr(c, 'provider')},
                {_str_expr(c, 'model')},
                {_str_expr(c, 'role')},
                {_str_expr(c, 'skill')},
                {_str_expr(c, 'status')},
                {_num_expr(c, 'latency_ms', 'DOUBLE')},
                {_str_expr(c, 'error_type')},
                {_is_operational_sql(c)},
                _is_archived
            FROM {tbl}
        """)

    health_list.append(
        _ingest_source_per_file(con, memory_dir, "model-performance.jsonl", "model_performance", "timestamp", _proj_mp)
    )

    # 8. dashboard-history.jsonl (+ .gz)
    def _proj_dh(c_con: duckdb.DuckDBPyConnection, tbl: str, c: set[str]) -> None:
        ts_e = _str_expr(c, "generated_at")
        if "not_green" in c:
            ng_e = (
                "CASE WHEN not_green IS NULL THEN NULL "
                "WHEN typeof(not_green) = 'JSON' THEN TRY_CAST(json_array_length(not_green) AS INTEGER) "
                "ELSE TRY_CAST(len(not_green) AS INTEGER) END"
            )
        else:
            ng_e = "CAST(NULL AS INTEGER)"
        c_con.execute(f"""
            INSERT INTO dashboard_history
            SELECT
                {ts_e},
                ({ts_e} IS NOT NULL AND TRIM({ts_e}) <> ''),
                {_str_expr(c, 'overall_status')},
                {_num_expr(c, 'score_pct', 'DOUBLE')},
                {ng_e},
                _is_archived
            FROM {tbl}
        """)

    health_list.append(
        _ingest_source_per_file(con, memory_dir, "dashboard-history.jsonl", "dashboard_history", "generated_at", _proj_dh)
    )

    con.executemany(
        "INSERT INTO source_health VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (
                item["source"],
                item["files_read"],
                item["files_unreadable"],
                item["files_skipped"],
                item["rows_loaded"],
                item["corrupt_lines"],
                item["min_timestamp"],
                item["max_timestamp"],
                item["degraded"],
            )
            for item in health_list
        ],
    )

    if views_sql_path.is_file():
        con.execute(views_sql_path.read_text(encoding="utf-8"))

    # Sellar el sandbox DESPUES de materializar tablas y vistas en memoria.
    con.execute("SET enable_external_access = false;")
    con.execute("SET lock_configuration = true;")

    load_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    drops_path = memory_dir / ".tool-telemetry-drops.json"
    drops: dict[str, int] = {}
    if drops_path.is_file():
        try:
            raw_d = json.loads(drops_path.read_text(encoding="utf-8"))
            if isinstance(raw_d, dict):
                drops = {str(k): int(v) for k, v in raw_d.items() if isinstance(v, int)}
        except Exception:
            pass

    meta = {
        "engine": f"duckdb-in-memory ({duckdb.__version__})",
        "persistent_db_files": 0,
        "load_ms": load_ms,
        "degraded": any(item["degraded"] for item in health_list),
        "total_rows": sum(item["rows_loaded"] for item in health_list),
        "sources": health_list,
        "hook_drops": drops,
        "coverage_notes": {
            "claude_cli": "live PostToolUse + PostToolUseFailure -> experience-events.jsonl",
            "agy_cli": "live PostToolUse -> tool-telemetry.jsonl (exit_code=null unless error text reports code)",
            "codex_cli": "live PostToolUse -> tool-telemetry.jsonl (requires one-time approval in /hooks)",
            "codex_mcp_bridge": "pending (isolated CODEX_HOME without hooks.json)",
        },
    }
    return con, meta


def execute_readonly_sql(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    *,
    max_rows: int = 200,
    timeout_s: float = 5.0,
) -> tuple[list[str], list[list[Any]], bool]:
    """Ejecuta exclusivamente una unica sentencia SELECT con limite de filas y timeout."""
    stmts = con.extract_statements(sql)
    if len(stmts) != 1:
        raise ValueError(f"Se exige exactamente 1 sentencia SQL SELECT (recibidas: {len(stmts)})")
    if stmts[0].type != duckdb.StatementType.SELECT:
        raise ValueError(f"Solo se permiten consultas SELECT (recibido: {stmts[0].type})")

    timer = threading.Timer(max(0.5, timeout_s), con.interrupt)
    timer.start()
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in (cur.description or [])]
        fetched = cur.fetchmany(max_rows + 1)
        truncated = len(fetched) > max_rows
        rows = [list(r) for r in fetched[:max_rows]]
        return cols, rows, truncated
    finally:
        timer.cancel()


def build_summary(con: duckdb.DuckDBPyConnection, meta: dict[str, Any]) -> dict[str, Any]:
    def query_dicts(sql: str) -> list[dict[str, Any]]:
        cols, rows, _ = execute_readonly_sql(con, sql, max_rows=50, timeout_s=5.0)
        return [dict(zip(cols, r)) for r in rows]

    return {
        "meta": meta,
        "command_error_rates_by_agent": query_dicts("SELECT * FROM v_command_error_rates_by_agent LIMIT 15"),
        "top_failing_commands": query_dicts("SELECT * FROM v_top_failing_commands LIMIT 10"),
        "gate_stability_top_non_ok": query_dicts("SELECT * FROM v_gate_stability WHERE non_ok_runs > 0 LIMIT 10"),
        "observability_gaps": query_dicts("SELECT * FROM v_observability_gaps"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Consulta analitica DuckDB en memoria sobre telemetria canonica de penta-agent."
    )
    parser.add_argument("--root", type=Path, default=ROOT, help="Raiz del repo penta-agent")
    parser.add_argument("--summary", action="store_true", help="Emitir resumen analitico completo")
    parser.add_argument("--sql", type=str, default=None, help="Consulta SELECT de solo lectura sobre las vistas")
    parser.add_argument("--limit", type=int, default=200, help="Tope de filas (max 1000)")
    parser.add_argument("--timeout", type=float, default=5.0, help="Timeout en segundos para --sql")
    parser.add_argument("--json", action="store_true", help="Salida JSON")
    args = parser.parse_args()

    max_rows = max(1, min(1000, args.limit))
    con, meta = open_telemetry_connection(args.root)
    try:
        if args.sql:
            cols, rows, truncated = execute_readonly_sql(con, args.sql, max_rows=max_rows, timeout_s=args.timeout)
            out = {
                "meta": {"load_ms": meta["load_ms"], "degraded": meta["degraded"], "truncated": truncated},
                "columns": cols,
                "rows": rows,
            }
            if args.json:
                print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
            else:
                print("\t".join(cols))
                for r in rows:
                    print("\t".join("" if v is None else str(v) for v in r))
                if truncated:
                    print(f"... (truncado a {max_rows} filas)", file=sys.stderr)
            return 0

        summary = build_summary(con, meta)
        if args.json or args.summary:
            print(json.dumps(summary, indent=2, ensure_ascii=False, default=str))
        else:
            print(f"Loaded {meta['total_rows']} rows in {meta['load_ms']} ms (degraded={meta['degraded']})")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
