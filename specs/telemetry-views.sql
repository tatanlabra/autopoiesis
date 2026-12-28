-- Vistas analiticas en DuckDB en memoria para penta-agent (sin archivo .duckdb persistente).
-- Uso recomendado (carga segura, manejo de rotaciones, lock compartido y sandbox SQL):
--   python3 scripts/query_telemetry.py --summary --json
--   python3 scripts/query_telemetry.py --sql "SELECT * FROM v_command_error_rates_by_agent"

CREATE OR REPLACE VIEW v_tool_telemetry_dedup AS
SELECT
    event_id,
    timestamp,
    agent,
    provider,
    tool_name,
    strategy_key,
    command_signature,
    status,
    exit_code,
    tool_duration_ms,
    repo_scope,
    source,
    is_operational,
    is_archived
FROM tool_telemetry
QUALIFY ROW_NUMBER() OVER (
    PARTITION BY event_id
    ORDER BY
        CASE status
            WHEN 'failure' THEN 1
            WHEN 'timeout' THEN 2
            WHEN 'success' THEN 3
            ELSE 4
        END ASC,
        timestamp DESC NULLS LAST
) = 1;

CREATE OR REPLACE VIEW v_experience_events_dedup AS
SELECT *
FROM experience_events
QUALIFY ROW_NUMBER() OVER (
    PARTITION BY event_id
    ORDER BY is_archived ASC, timestamp DESC NULLS LAST
) = 1;

CREATE OR REPLACE VIEW v_all_tool_events AS
SELECT
    event_id,
    timestamp,
    agent,
    provider,
    tool_name,
    strategy_key,
    command_signature,
    CASE
        WHEN exit_code = 0 AND status = 'success' THEN 'success'
        WHEN status = 'timeout' OR exit_code = 124 THEN 'timeout'
        WHEN (exit_code IS NOT NULL AND exit_code <> 0) OR status IN ('failure', 'error', 'blocked') THEN 'failure'
        WHEN status = 'success' THEN 'success'
        ELSE 'unknown'
    END AS norm_status,
    exit_code,
    tool_duration_ms,
    repo_scope,
    source,
    'experience_events' AS ledger_origin,
    is_operational,
    is_archived
FROM v_experience_events_dedup
WHERE COALESCE(event_type, '') NOT IN ('context', 'context_revocation', 'context_supersede')
  AND (command_signature IS NOT NULL OR tool_name IS NOT NULL)
UNION ALL
SELECT
    event_id,
    timestamp,
    agent,
    provider,
    tool_name,
    strategy_key,
    command_signature,
    CASE
        WHEN status IN ('success', 'failure', 'timeout', 'unknown') THEN status
        ELSE 'unknown'
    END AS norm_status,
    exit_code,
    tool_duration_ms,
    repo_scope,
    source,
    'tool_telemetry' AS ledger_origin,
    is_operational,
    is_archived
FROM v_tool_telemetry_dedup;

CREATE OR REPLACE VIEW v_command_error_rates_by_agent AS
SELECT
    agent,
    ledger_origin,
    COUNT(*) AS total_events,
    SUM(CASE WHEN norm_status = 'success' THEN 1 ELSE 0 END) AS successes,
    SUM(CASE WHEN norm_status = 'failure' THEN 1 ELSE 0 END) AS failures,
    SUM(CASE WHEN norm_status = 'timeout' THEN 1 ELSE 0 END) AS timeouts,
    SUM(CASE WHEN norm_status = 'unknown' THEN 1 ELSE 0 END) AS unknowns,
    ROUND(100.0 * SUM(CASE WHEN norm_status IN ('failure', 'timeout') THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 2) AS error_rate_pct,
    ROUND(MEDIAN(tool_duration_ms), 1) AS p50_duration_ms
FROM v_all_tool_events
WHERE is_operational = TRUE
GROUP BY agent, ledger_origin
ORDER BY total_events DESC;

CREATE OR REPLACE VIEW v_top_failing_commands AS
SELECT
    agent,
    COALESCE(command_signature, tool_name, 'unknown') AS command_or_tool,
    COUNT(*) AS failure_count
FROM v_all_tool_events
WHERE is_operational = TRUE AND norm_status IN ('failure', 'timeout')
GROUP BY agent, command_or_tool
ORDER BY failure_count DESC;

CREATE OR REPLACE VIEW v_gate_stability AS
SELECT
    name,
    phase,
    COUNT(*) AS runs,
    SUM(CASE WHEN result = 'ok' THEN 1 ELSE 0 END) AS ok_runs,
    SUM(CASE WHEN result <> 'ok' THEN 1 ELSE 0 END) AS non_ok_runs,
    ROUND(100.0 * SUM(CASE WHEN result <> 'ok' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 2) AS non_ok_pct,
    ROUND(MEDIAN(ms), 1) AS p50_ms,
    ROUND(QUANTILE_CONT(ms, 0.95), 1) AS p95_ms,
    SUM(CASE WHEN NOT timestamp_known THEN 1 ELSE 0 END) AS rows_timestamp_unknown
FROM gate_timings
GROUP BY name, phase
ORDER BY non_ok_runs DESC, p95_ms DESC;

CREATE OR REPLACE VIEW v_retrieval_trend AS
SELECT
    SUBSTR(timestamp, 1, 10) AS day,
    COUNT(*) AS evals,
    ROUND(AVG(recall_at_5), 4) AS avg_recall_at_5,
    ROUND(AVG(ndcg_at_5), 4) AS avg_ndcg_at_5,
    ROUND(AVG(mrr), 4) AS avg_mrr,
    MAX(failed_cases) AS max_failed_cases
FROM retrieval_metrics
WHERE timestamp_known
GROUP BY day
ORDER BY day DESC;

CREATE OR REPLACE VIEW v_longitudinal_migrations AS
SELECT
    recorded_at,
    host_idle,
    load_avg_1m,
    capa1_steady_ms,
    capa1_rag_rows_p50_ms,
    capa3_speedup_median,
    capa3_speedup_ci95_low,
    capa3_speedup_ci95_high,
    capa3_parity_all,
    gold_recall_at_5,
    gold_ndcg_at_5,
    gold_neg_abstention,
    rag_cache_ttl_test_passed
FROM longitudinal_benchmarks
ORDER BY recorded_at DESC;

CREATE OR REPLACE VIEW v_observability_gaps AS
SELECT
    'gate_timings_timestamp_unknown' AS gap_name,
    COUNT(*) AS affected_rows,
    'Filas historicas de gate-timings.jsonl previas al fix de timestamp UTC' AS detail
FROM gate_timings WHERE NOT timestamp_known
UNION ALL
SELECT
    'experience_events_archived_gz' AS gap_name,
    COUNT(*) AS affected_rows,
    'Eventos en .jsonl.YYYYMM.gz rotados (ahora visibles junto al vivo)' AS detail
FROM experience_events WHERE is_archived
UNION ALL
SELECT
    'synthetic_events_excluded_from_ops' AS gap_name,
    COUNT(*) AS affected_rows,
    'Eventos sinteticos de eval_harness separados de metricas operativas' AS detail
FROM model_performance WHERE is_operational = FALSE
UNION ALL
SELECT
    'corrupt_jsonl_lines_total' AS gap_name,
    COALESCE(SUM(corrupt_lines), 0) AS affected_rows,
    'Lineas JSON malformadas detectadas al cargar fuentes' AS detail
FROM source_health;
