#!/usr/bin/env python3
"""Pruebas unitarias e integrales para record_tool_telemetry.py, query_telemetry.py y rotacion segura."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import query_telemetry as qt  # noqa: E402
import record_tool_telemetry as rtt  # noqa: E402
from telemetry_provenance import is_synthetic_evaluation_event  # noqa: E402


class TestRecordToolTelemetry(unittest.TestCase):
    def test_allowlist_blocks_glued_flag_secrets_and_free_args(self) -> None:
        adversarial = [
            "mysql -pFAKEPASS123 mydb",
            "curl -uuser:FAKEPASS123 https://internal.local/api",
            "curl --user=alice:FAKEPASS123 https://internal.local/api",
            "sshpass -pFAKEPASS123 ssh user@10.0.0.1",
            "curl -H 'Authorization: Bearer " + "sk-" + "1234567890abcdef' https://api.example.com",
            "API_KEY=topsecretvalue99 python3 run.py",
            "cd /tmp && curl -uuser:FAKEPASS123 https://x",
            "echo 12.345.678-9",
        ]
        for cmd in adversarial:
            sig, secret = rtt.sanitize_command_allowlist(cmd)
            self.assertTrue(secret, f"Debio detectar secreto en: {cmd}")
            self.assertEqual(sig, "[redacted:secret]")
            self.assertNotIn("FAKEPASS123", sig or "")
            self.assertNotIn("topsecret", sig or "")
            self.assertNotIn("12.345.678-9", sig or "")

        self.assertEqual(rtt.sanitize_command_allowlist("git status --short /private/path"), ("git status", False))
        self.assertEqual(rtt.sanitize_command_allowlist("cd /private/dir && python3 run.py"), ("python3", False))
        self.assertEqual(rtt.sanitize_command_allowlist("timeout 30 python3 -c 'import os; print(1)'"), ("python3", False))
        self.assertEqual(rtt.sanitize_command_allowlist("my_custom_secret_binary --foo bar"), ("other", False))

    def test_private_markers_never_survive_in_adapters(self) -> None:
        agy_rec = rtt.adapt_agy_payload({
            "conversationId": "FAKE-PRIVATE-SESSION",
            "stepIdx": 2,
            "cwd": "/tmp/FAKE-PRIVATE-REPO",
            "toolCall": {
                "id": "FAKE-PRIVATE-ID",
                "name": "call_mcp_tool",
                "args": {"ServerName": "FAKE-PRIVATE-SERVER", "ToolName": "FAKE-PRIVATE-TOOL"},
            },
        })
        rendered = json.dumps(agy_rec)
        for forbidden in ("FAKE-PRIVATE-ID", "FAKE-PRIVATE-REPO", "FAKE-PRIVATE-SERVER", "FAKE-PRIVATE-TOOL", "FAKE-PRIVATE-SESSION"):
            self.assertNotIn(forbidden, rendered)
        self.assertEqual(agy_rec["strategy_key"], "mcp:other_server:other_mcp_tool")
        self.assertTrue(agy_rec["repo_scope"].startswith("repo-"))
        self.assertTrue(agy_rec["tool_use_id"].startswith("tu-"))

        # Unknown tool name -> other_tool; empty tool_use_id even with session_id -> unique UUIDs (no collision)
        r1 = rtt.adapt_codex_payload({"session_id": "same-session", "tool_name": "shell", "tool_input": {"command": "git status"}})
        r2 = rtt.adapt_codex_payload({"session_id": "same-session", "tool_name": "shell", "tool_input": {"command": "git diff"}})
        self.assertNotEqual(r1["event_id"], r2["event_id"])
        r3 = rtt.adapt_codex_payload({"tool_name": "SECRET_CUSTOM_TOOL", "cwd": "/tmp/FAKE-PRIVATE-REPO"})
        self.assertEqual(r3["tool_name"], "other_tool")
        self.assertNotIn("SECRET_CUSTOM_TOOL", json.dumps(r3))

    def test_agy_and_codex_adapters_status_semantics(self) -> None:
        agy_ok = rtt.adapt_agy_payload({
            "conversationId": "conv-abc",
            "stepIdx": 7,
            "toolCall": {"id": "tc-1", "name": "run_command", "args": {"CommandLine": "git diff --stat"}},
        })
        self.assertEqual(agy_ok["command_signature"], "git diff")
        self.assertEqual(agy_ok["status"], "unknown")
        self.assertIsNone(agy_ok["exit_code"])

        agy_err = rtt.adapt_agy_payload({
            "conversationId": "conv-abc",
            "stepIdx": 8,
            "toolCall": {"id": "tc-2", "name": "run_command", "args": {"CommandLine": "pytest tests/"}},
            "error": "Command exited with code 2",
        })
        self.assertEqual(agy_err["status"], "failure")
        self.assertEqual(agy_err["exit_code"], 2)

        codex_exec = rtt.adapt_codex_payload({
            "session_id": "sess-1",
            "tool_use_id": "tu-1",
            "tool_name": "functions.exec",
            "tool_input": {},
            "tool_response": {"output": "done"},
        })
        self.assertEqual(codex_exec["status"], "unknown")
        self.assertIsNone(codex_exec["exit_code"])
        self.assertEqual(codex_exec["strategy_key"], "exec:functions.exec")

        codex_to = rtt.adapt_codex_payload({
            "session_id": "sess-1",
            "tool_use_id": "tu-2",
            "tool_name": "shell",
            "tool_input": {"command": "pytest tests/"},
            "tool_response": {"exit_code": 124, "duration_ms": 5000},
        })
        self.assertEqual(codex_to["status"], "timeout")
        self.assertEqual(codex_to["exit_code"], 124)
        self.assertEqual(codex_to["tool_duration_ms"], 5000)

    def test_hook_cli_latency_and_fail_safe_on_bad_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "memory").mkdir()
            py_bin = "/usr/bin/python3" if Path("/usr/bin/python3").is_file() else sys.executable
            proc = subprocess.run(
                [py_bin, str(ROOT / "scripts" / "record_tool_telemetry.py"), "--agent", "agy", "--root", str(root)],
                input="{broken json",
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout.strip(), "{}")

            payload = json.dumps({
                "conversationId": "conv-lat",
                "stepIdx": 1,
                "toolCall": {"id": "tc-lat", "name": "run_command", "args": {"CommandLine": "git status"}},
            })
            times_ms = []
            for _ in range(15):
                t0 = time.perf_counter()
                p = subprocess.run(
                    [py_bin, str(ROOT / "scripts" / "record_tool_telemetry.py"), "--agent", "agy", "--root", str(root)],
                    input=payload,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                times_ms.append((time.perf_counter() - t0) * 1000.0)
                self.assertEqual(p.returncode, 0)
                self.assertEqual(p.stdout.strip(), "{}")
            times_ms.sort()
            p95 = times_ms[int(0.95 * (len(times_ms) - 1))]
            self.assertLess(p95, 100.0, f"Hook p95 {p95:.1f} ms supero 100 ms")
            self.assertEqual(stat.S_IMODE((root / "memory" / "tool-telemetry.jsonl").stat().st_mode), 0o600)

    def test_claude_adapter_cli_records_fail_closed_event(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "memory").mkdir()
            # 1. Documented Claude Code PostToolUse payload (stdout mentioning 'Exit code: 3' must NOT invent a failure)
            ok_payload = json.dumps({
                "hook_event_name": "PostToolUse",
                "session_id": "claude-sess-1",
                "tool_use_id": "toolu_123",
                "tool_name": "Bash",
                "tool_input": {"command": "cat run.log"},
                "tool_response": {"stdout": "Exit code: 3\n", "stderr": "", "interrupted": False},
                "cwd": td,
            })
            # 2. Documented Claude Code PostToolUseFailure payload
            fail_payload = json.dumps({
                "hook_event_name": "PostToolUseFailure",
                "session_id": "claude-sess-1",
                "tool_use_id": "toolu_124",
                "tool_name": "Bash",
                "tool_input": {"command": "pytest tests/"},
                "error": "Command exited with non-zero status",
                "cwd": td,
            })
            # 3. Arbitrary hook_event_name must be allowlisted (fail-closed)
            weird_payload = json.dumps({
                "hook_event_name": "SecretCustomEventName",
                "session_id": "claude-sess-1",
                "tool_use_id": "toolu_125",
                "tool_name": "Read",
                "cwd": td,
            })
            for raw in (ok_payload, fail_payload, weird_payload):
                proc = subprocess.run(
                    [sys.executable, str(ROOT / "scripts" / "record_tool_telemetry.py"), "--agent", "claude", "--root", str(root)],
                    input=raw,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0)
            rows = [json.loads(line) for line in (root / "memory" / "tool-telemetry.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["agent"], "claude")
            self.assertEqual(rows[0]["provider"], "anthropic")
            self.assertEqual(rows[0]["command_signature"], "cat")
            self.assertEqual(rows[0]["status"], "success")
            self.assertEqual(rows[1]["status"], "failure")
            self.assertEqual(rows[1]["command_signature"], "pytest")
            self.assertEqual(rows[2]["source"], "claude_hook:other_hook_event")


class TestQueryTelemetryDuckDB(unittest.TestCase):
    def test_provenance_parity_all_edge_cases(self) -> None:
        """Verifica paridad exacta SQL vs telemetry_provenance.py en los 4 contraejemplos de Codex + filas mixtas de Claude."""
        cases = [
            # (id, event_dict)
            ("null_op", {"timestamp": "2026-12-27T10:00:00Z", "provider": "openai", "model": "m", "status": "ok"}),
            ("bool_true", {"timestamp": "2026-12-27T10:01:00Z", "provider": "openai", "model": "m", "status": "ok", "operational_usage": True}),
            ("bool_false", {"timestamp": "2026-12-27T10:02:00Z", "provider": "openai", "model": "m", "status": "ok", "operational_usage": False}),
            ("str_false", {"timestamp": "2026-12-27T10:03:00Z", "provider": "openai", "model": "m", "status": "ok", "operational_usage": "false"}),
            ("meta_padded", {"timestamp": "2026-12-27T10:04:00Z", "provider": "openai", "model": "m", "status": "ok", "metadata": {"source": " EVAL_HARNESS "}}),
            ("meta_nested", {"timestamp": "2026-12-27T10:05:00Z", "provider": "openai", "model": "m", "status": "ok", "metadata": {"nested": {"source": "eval_harness"}}}),
            ("meta_op_false", {"timestamp": "2026-12-27T10:06:00Z", "provider": "openai", "model": "m", "status": "ok", "metadata": {"operational_usage": False}}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = root / "memory"
            mem.mkdir()
            (mem / "model-performance.jsonl").write_text(
                "\n".join(json.dumps({**ev, "role": cid}) for cid, ev in cases) + "\n",
                encoding="utf-8",
            )
            con, _ = qt.open_telemetry_connection(root)
            try:
                _, rows, _ = qt.execute_readonly_sql(
                    con, "SELECT role, is_operational FROM model_performance"
                )
                sql_map = {r[0]: r[1] for r in rows}
                for cid, ev in cases:
                    py_op = not is_synthetic_evaluation_event(ev)
                    self.assertIsNotNone(sql_map[cid], f"is_operational no puede ser NULL para {cid}")
                    self.assertEqual(sql_map[cid], py_op, f"Divergencia en {cid}: SQL={sql_map[cid]} vs Python={py_op}")
            finally:
                con.close()

    def test_cross_file_type_drift_corrupt_plus_clean_and_same_second_events(self) -> None:
        """Cubre: (1) booleano false en .gz + string 'false' en vivo sin coercion;
        (2) archivo .gz corrupto + archivo vivo sano conservando todas las filas validas;
        (3) dos eventos reales en el mismo segundo con distinta duracion/comando no se colapsan;
        (4) dashboard_history corrupto calcula json_array_length de not_green."""
        import gzip

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = root / "memory"
            mem.mkdir()

            # (1) Cross-file operational_usage: .gz tiene boolean false (sintetico), vivo tiene string "false" (operativo)
            with gzip.open(mem / "model-performance.jsonl.202611.gz", "wt", encoding="utf-8") as gz:
                gz.write(json.dumps({"timestamp": "2026-11-10T10:00:00Z", "provider": "openai", "model": "m", "role": "arch_false", "status": "ok", "operational_usage": False}) + "\n")
            (mem / "model-performance.jsonl").write_text(
                json.dumps({"timestamp": "2026-12-10T10:00:00Z", "provider": "openai", "model": "m", "role": "live_str_false", "status": "ok", "operational_usage": "false"}) + "\n",
                encoding="utf-8",
            )

            # (2) + (3) .gz con 2 filas + 1 linea corrupta, y vivo con 2 filas en el mismo segundo con distinta duracion
            with gzip.open(mem / "experience-events.jsonl.202611.gz", "wt", encoding="utf-8") as gz:
                gz.write(json.dumps({"timestamp": "2026-11-10T10:00:00Z", "agent": "claude", "tool_name": "Bash", "command_signature": "git status", "status": "success", "exit_code": 0, "tool_duration_ms": 10}) + "\n")
                gz.write("{broken_gz_line\n")
                gz.write(json.dumps({"timestamp": "2026-11-10T10:00:01Z", "agent": "claude", "tool_name": "Bash", "command_signature": "git diff", "status": "success", "exit_code": 0, "tool_duration_ms": 20}) + "\n")
            (mem / "experience-events.jsonl").write_text(
                json.dumps({"timestamp": "2026-12-10T10:00:00Z", "agent": "claude", "tool_name": "Read", "command_signature": None, "status": "success", "exit_code": 0, "tool_duration_ms": 15, "command": "a"}) + "\n"
                + json.dumps({"timestamp": "2026-12-10T10:00:00Z", "agent": "claude", "tool_name": "Read", "command_signature": None, "status": "success", "exit_code": 0, "tool_duration_ms": 99, "command": "b"}) + "\n",
                encoding="utf-8",
            )

            # (4) dashboard_history con linea corrupta + lista not_green de 2 elementos
            (mem / "dashboard-history.jsonl").write_text(
                json.dumps({"generated_at": "2026-12-27T10:00:00Z", "overall_status": "warn", "score_pct": 95.0, "not_green": ["a", "b"]}) + "\n"
                + "{corrupt_dh\n",
                encoding="utf-8",
            )

            con, meta = qt.open_telemetry_connection(root)
            try:
                # (1) Paridad entre archivos
                _, mp_rows, _ = qt.execute_readonly_sql(con, "SELECT role, is_operational FROM model_performance")
                mp_map = {r[0]: r[1] for r in mp_rows}
                self.assertFalse(mp_map["arch_false"])
                self.assertTrue(mp_map["live_str_false"])

                # (2) + (3) 4 filas validas conservadas (2 de .gz corrupto + 2 de vivo en el mismo segundo), 0 files_unreadable
                _, exp_cnt, _ = qt.execute_readonly_sql(con, "SELECT COUNT(*) FROM v_experience_events_dedup")
                self.assertEqual(exp_cnt[0][0], 4)
                exp_health = [s for s in meta["sources"] if s["source"] == "experience-events.jsonl"][0]
                self.assertEqual(exp_health["files_unreadable"], 0)
                self.assertEqual(exp_health["corrupt_lines"], 1)

                # (4) not_green_count == 2 (no 13 por longitud del string JSON)
                _, dh_rows, _ = qt.execute_readonly_sql(con, "SELECT not_green_count FROM dashboard_history")
                self.assertEqual(dh_rows[0][0], 2)
            finally:
                con.close()

    def test_schema_drift_dedup_and_crash_idempotent_rotation(self) -> None:
        """Cubre los 2 P1 de Codex R3: (1) misma fila en .gz con columnas extra y en vivo sin ellas
        colapsa a 1 evento (tasa 50 %, no 66.67 %); (2) reintento tras caida con staging + stamp no duplica."""
        import gzip
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = root / "memory"
            mem.mkdir()

            base_fail = {"timestamp": "2026-12-27T10:00:00Z", "agent": "claude", "tool_name": "Bash", "command_signature": "pytest", "status": "failure", "exit_code": 1}
            base_ok = {"timestamp": "2026-12-27T10:01:00Z", "agent": "claude", "tool_name": "Bash", "command_signature": "pytest", "status": "success", "exit_code": 0}
            # .gz tiene base_fail + una fila con columna extra legacy
            with gzip.open(mem / "experience-events.jsonl.202612.gz", "wt", encoding="utf-8") as gz:
                gz.write(json.dumps({**base_fail, "extra_legacy_col": "legacy"}) + "\n")
            # vivo tiene copia exacta de base_fail (sin extra_legacy_col) + base_ok
            (mem / "experience-events.jsonl").write_text(
                json.dumps(base_fail) + "\n" + json.dumps(base_ok) + "\n",
                encoding="utf-8",
            )
            con, _ = qt.open_telemetry_connection(root)
            try:
                _, rows, _ = qt.execute_readonly_sql(
                    con, "SELECT total_events, failures, error_rate_pct FROM v_command_error_rates_by_agent WHERE agent = 'claude'"
                )
                self.assertEqual(tuple(rows[0]), (2, 1, 50.0))
            finally:
                con.close()

            # (1b) Mismo evento pero uno sintetico (operational_usage=False) y otro operativo: NO deben colapsar
            (mem / "experience-events.jsonl").write_text(
                json.dumps({**base_fail, "operational_usage": False}) + "\n"
                + json.dumps({**base_fail, "operational_usage": True}) + "\n",
                encoding="utf-8",
            )
            (mem / "experience-events.jsonl.202612.gz").unlink()
            con2, _ = qt.open_telemetry_connection(root)
            try:
                _, rows2, _ = qt.execute_readonly_sql(
                    con2, "SELECT total_events, failures FROM v_command_error_rates_by_agent WHERE agent = 'claude'"
                )
                self.assertEqual(tuple(rows2[0]), (1, 1))
            finally:
                con2.close()

            # (2) 2-phase commit en rotacion: (a) caida tras mv .gz antes de rm staging (incluso con archivo de mes distinto al actual)
            # no duplica; (b) dos lotes consecutivos identicos SI se conservan ambos (2 lineas).
            scripts_dir = root / "scripts"
            scripts_dir.mkdir()
            rot = scripts_dir / "rotate_memory_logs.sh"
            rot.write_text((ROOT / "scripts" / "rotate_memory_logs.sh").read_text(encoding="utf-8"), encoding="utf-8")
            rot.chmod(0o755)
            now_t = time.gmtime()
            prev_y, prev_m = (now_t.tm_year - 1, 12) if now_t.tm_mon == 1 else (now_t.tm_year, now_t.tm_mon - 1)
            prev_ym = f"{prev_y:04d}{prev_m:02d}"
            prev_archive = mem / f"tool-telemetry.jsonl.{prev_ym}.gz"
            tt_ev = json.dumps({
                "event_id": "evt-crash-1", "timestamp": "2026-11-30T23:59:59Z", "policy_version": "v3_penta",
                "agent": "codex", "provider": "openai", "tool_name": "shell", "strategy_key": "exec:git",
                "command_signature": "git status", "status": "failure", "exit_code": 1, "operational_usage": True,
            }) + "\n"
            staging = mem / ".tool-telemetry.jsonl.rotating"
            txfile = mem / ".tool-telemetry.jsonl.rotate-tx"
            staging.write_text(tt_ev, encoding="utf-8")
            with gzip.open(prev_archive, "wt", encoding="utf-8") as gz:
                gz.write(tt_ev)
            target_sha = hashlib.sha256(prev_archive.read_bytes()).hexdigest()
            txfile.write_text(f"archive={prev_archive.name}\ntarget_sha={target_sha}\n", encoding="utf-8")
            (mem / "tool-telemetry.jsonl").write_text("", encoding="utf-8")

            res = subprocess.run(["bash", str(rot)], env={**os.environ, "ROTATE_THRESHOLD": "0"}, capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(staging.exists())
            self.assertFalse(txfile.exists())
            with gzip.open(prev_archive, "rt", encoding="utf-8") as gz:
                self.assertEqual(len([l for l in gz.read().splitlines() if l.strip()]), 1)

            # (b) Dos lotes consecutivos identicos en el mes actual deben conservarse ambos (2 lineas)
            ts_ym = time.strftime("%Y%m", time.gmtime())
            cur_archive = mem / f"tool-telemetry.jsonl.{ts_ym}.gz"
            for _ in range(2):
                (mem / "tool-telemetry.jsonl").write_text(tt_ev, encoding="utf-8")
                r2 = subprocess.run(["bash", str(rot)], env={**os.environ, "ROTATE_THRESHOLD": "0"}, capture_output=True, text=True, check=False)
                self.assertEqual(r2.returncode, 0, r2.stderr)
            with gzip.open(cur_archive, "rt", encoding="utf-8") as gz:
                self.assertEqual(len([l for l in gz.read().splitlines() if l.strip()]), 2)

    def test_dedup_no_column_mixing_context_excluded_and_sandbox(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = root / "memory"
            mem.mkdir()

            # Context event (debe excluirse de v_all_tool_events) + 1 Bash failure sin operational_usage + 1 Bash success con operational_usage + 1 linea corrupta
            (mem / "experience-events.jsonl").write_text(
                json.dumps({"event_type": "context", "timestamp": "2026-12-27T09:00:00Z", "agent": "memory-curator", "tool_name": "Context", "status": "success"}) + "\n"
                + json.dumps({"timestamp": "2026-12-27T10:00:00Z", "agent": "claude", "tool_name": "Bash", "command_signature": "git status", "status": "failure", "exit_code": 1}) + "\n"
                + json.dumps({"timestamp": "2026-12-27T10:05:00Z", "agent": "claude", "tool_name": "Bash", "command_signature": "git status", "status": "success", "exit_code": 0, "operational_usage": True}) + "\n"
                + "{corrupt_json_line\n",
                encoding="utf-8",
            )
            (mem / "experience-events.jsonl.202607.gz.merged.bak").write_bytes(b"NOT_GZIP_BAK")

            # Duplicado con campos distintos para mismo event_id: debe elegir 1 fila completa (failure, 2), sin mezclar unknown + 2
            ev1 = {
                "event_id": "evt-dup-1", "timestamp": "2026-01-01T00:00:00Z", "policy_version": "v3_penta",
                "agent": "agy", "provider": "google", "tool_name": "run_command", "strategy_key": "exec:pytest",
                "command_signature": "pytest", "status": "unknown", "exit_code": None, "operational_usage": True,
            }
            ev2 = {
                **ev1, "timestamp": "2026-01-02T00:00:00Z", "status": "failure", "exit_code": 2,
            }
            (mem / "tool-telemetry.jsonl").write_text(
                json.dumps(ev1) + "\n" + json.dumps(ev2) + "\n",
                encoding="utf-8",
            )

            con, meta = qt.open_telemetry_connection(root)
            try:
                self.assertEqual(list(root.rglob("*.duckdb*")), [])
                self.assertTrue(meta["degraded"])
                # Deduplicacion sin mezcla de columnas: 1 fila -> (2026-01-02..., failure, 2)
                _, d_rows, _ = qt.execute_readonly_sql(
                    con, "SELECT timestamp, status, exit_code FROM v_tool_telemetry_dedup"
                )
                self.assertEqual(len(d_rows), 1)
                self.assertEqual(d_rows[0][1], "failure")
                self.assertEqual(d_rows[0][2], 2)

                # Context excluido y Claude con 2 eventos (1 fallo, 1 exito -> 50.0%)
                _, c_rows, _ = qt.execute_readonly_sql(
                    con, "SELECT agent, total_events, failures, error_rate_pct FROM v_command_error_rates_by_agent"
                )
                by_ag = {r[0]: tuple(r[1:]) for r in c_rows}
                self.assertNotIn("memory-curator", by_ag)
                self.assertEqual(by_ag["claude"], (2, 1, 50.0))
                self.assertEqual(by_ag["agy"], (1, 1, 100.0))

                # Sandbox SQL
                with self.assertRaises(duckdb.Error):
                    qt.execute_readonly_sql(con, "SELECT * FROM read_text('/etc/os-release')")
                for bad_sql in (
                    "ATTACH '/tmp/evil.duckdb' AS evil",
                    "COPY experience_events TO '/tmp/out.csv'",
                    "SET enable_external_access = true",
                    "PRAGMA version",
                    "SELECT 1; SELECT 2",
                ):
                    with self.assertRaises((ValueError, duckdb.Error), msg=f"Debio rechazar: {bad_sql}"):
                        qt.execute_readonly_sql(con, bad_sql)
            finally:
                con.close()

        # memory_limit invalido rechazado
        with self.assertRaises(ValueError):
            qt.open_telemetry_connection(ROOT, memory_limit="256MB'; DROP TABLE x;--")

    def test_concurrent_writer_reader_and_rotation_no_loss(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mem = root / "memory"
            mem.mkdir()
            target = mem / "tool-telemetry.jsonl"
            for i in range(15):
                rec = rtt.adapt_codex_payload({
                    "session_id": "s-rot",
                    "tool_use_id": f"pre-{i}",
                    "tool_name": "shell",
                    "tool_input": {"command": "git status"},
                    "tool_response": {"exit_code": 0},
                })
                self.assertTrue(rtt.append_telemetry_locked(target, rec, budget_s=0.5))

            scripts_dir = root / "scripts"
            scripts_dir.mkdir()
            rot = scripts_dir / "rotate_memory_logs.sh"
            rot.write_text((ROOT / "scripts" / "rotate_memory_logs.sh").read_text(encoding="utf-8"), encoding="utf-8")
            rot.chmod(0o755)

            persisted = 0
            dropped = 0
            reader_counts: list[int] = []

            def writer() -> None:
                nonlocal persisted, dropped
                for j in range(25):
                    rec = rtt.adapt_codex_payload({
                        "session_id": "s-rot",
                        "tool_use_id": f"conc-{j}",
                        "tool_name": "shell",
                        "tool_input": {"command": "git status"},
                        "tool_response": {"exit_code": 0},
                    })
                    if rtt.append_telemetry_locked(target, rec, budget_s=1.0):
                        persisted += 1
                    else:
                        dropped += 1

            def reader() -> None:
                for _ in range(4):
                    c, _ = qt.open_telemetry_connection(root)
                    try:
                        _, r, _ = qt.execute_readonly_sql(c, "SELECT COUNT(*) FROM v_tool_telemetry_dedup")
                        reader_counts.append(r[0][0])
                    finally:
                        c.close()

            tw = threading.Thread(target=writer)
            tr = threading.Thread(target=reader)
            tw.start()
            tr.start()
            env = {**os.environ, "ROTATE_THRESHOLD": "10", "ROTATE_KEEP_MONTHS": "3"}
            res = subprocess.run(["bash", str(rot)], env=env, capture_output=True, text=True, check=False)
            tw.join()
            tr.join()
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(persisted + dropped, 25)
            # Ninguna lectura concurrente durante rotacion debio ver menos que los 15 pre-cargados
            for cnt in reader_counts:
                self.assertGreaterEqual(cnt, 15, f"Lectura concurrente vio perdida de filas: {cnt} < 15")

            con, meta = qt.open_telemetry_connection(root)
            try:
                self.assertFalse(meta["degraded"])
                _, rows, _ = qt.execute_readonly_sql(con, "SELECT COUNT(*) FROM v_tool_telemetry_dedup")
                self.assertEqual(rows[0][0], 15 + persisted)
            finally:
                con.close()

    def test_windows_non_posix_telemetry_lock_fallback(self) -> None:
        """Simula CPython en Windows nativo (sin fcntl, con y sin msvcrt) y verifica escritura+lectura."""
        script_dir = str(Path(rtt.__file__).resolve().parent)
        with tempfile.TemporaryDirectory() as tmp:
            code = f"""
import builtins, pathlib, sys, types
_real_import = builtins.__import__
def _block_fcntl(name, *args, **kwargs):
    if name == "fcntl":
        raise ModuleNotFoundError("No module named 'fcntl'")
    return _real_import(name, *args, **kwargs)
builtins.__import__ = _block_fcntl
sys.path.insert(0, {script_dir!r})
import record_tool_telemetry as rtt_w
import query_telemetry as qt_w
root = pathlib.Path({tmp!r})
mem = root / "memory"
mem.mkdir(parents=True, exist_ok=True)
target = mem / "tool-telemetry.jsonl"
rec = rtt_w.adapt_claude_payload({{
    "session_id": "win-sess",
    "tool_use_id": "win-1",
    "tool_name": "Bash",
    "tool_input": {{"command": "python -V"}},
    "tool_response": {{"exit_code": 0}},
}})
assert rtt_w.fcntl is None and qt_w.fcntl is None
assert rtt_w.append_telemetry_locked(target, rec) is True
rtt_w._bump_drop_counter(mem, "test_reason")
assert (mem / ".tool-telemetry-drops.json").is_file()
lines = target.read_text(encoding="utf-8").splitlines()
assert len(lines) == 1

# Also exercise the msvcrt locking path (lock/unlock + contention -> lock_timeout)
calls = []
fake_msvcrt = types.SimpleNamespace(
    LK_NBLCK=2, LK_RLCK=1, LK_UNLCK=0,
    locking=lambda fd, mode, nbytes: calls.append(mode),
)
rtt_w.msvcrt = fake_msvcrt
qt_w.msvcrt = fake_msvcrt
rec2 = rtt_w.adapt_claude_payload({{
    "session_id": "win-sess",
    "tool_use_id": "win-2",
    "tool_name": "Bash",
    "tool_input": {{"command": "git status"}},
    "tool_response": {{"exit_code": 0}},
}})
assert rtt_w.append_telemetry_locked(target, rec2) is True
assert calls == [2, 0], f"unexpected msvcrt calls: {{calls}}"

# Also exercise query_telemetry shared-lock path under msvcrt (if duckdb installed)
if getattr(qt_w, "duckdb", None) is not None:
    q_calls = []
    qt_w.msvcrt = types.SimpleNamespace(
        LK_NBLCK=2, LK_RLCK=1, LK_UNLCK=0,
        locking=lambda fd, mode, nbytes: q_calls.append(mode),
    )
    specs_dir = root / "specs"
    specs_dir.mkdir(exist_ok=True)
    orig_views = pathlib.Path({script_dir!r}).parent / "specs" / "telemetry-views.sql"
    (specs_dir / "telemetry-views.sql").write_text(orig_views.read_text(encoding="utf-8"), encoding="utf-8")
    con, meta = qt_w.open_telemetry_connection(root)
    try:
        assert not meta["degraded"], meta
        _, rows, _ = qt_w.execute_readonly_sql(con, "SELECT COUNT(*) FROM v_tool_telemetry_dedup")
        assert rows[0][0] == 2, rows
    finally:
        con.close()
    assert 2 in q_calls and 0 in q_calls, f"unexpected query msvcrt calls: {{q_calls}}"

# Contention path raises OSError -> BlockingIOError -> returns False without crash
def _always_busy(fd, mode, nbytes):
    raise OSError("locked by peer")
rtt_w.msvcrt = types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=_always_busy)
assert rtt_w.append_telemetry_locked(target, rec2, budget_s=0.01) is False
"""
            res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"stdout={res.stdout}\nstderr={res.stderr}")

    def test_redaction_covers_windows_home_and_private_paths(self) -> None:
        """Rutas de usuario y directorios privados de Windows deben redactarse igual que POSIX."""
        import redaction_primitives as rp
        import session_recall_layer3 as l3

        samples = [
            (r"opened C:\Users\alice\work\repo.py", "alice", "<home>"),
            ("opened D:/users/Bob.Smith/notes.md", "Bob.Smith", "<home>"),
            (r'json "{\"path\":\"C:\\\\Users\\\\Alice\\\\.ssh\\\\id_ed25519\"}"', "id_ed25519", "[PRIVATE_PATH_REDACTED]"),
            (r"space path C:\Users\John Doe\Documents\plan.md", "John Doe", "<home>"),
            (r"cfg C:\Users\John Doe\.config\Code\User\settings.json", "settings.json", "[PRIVATE_PATH_REDACTED]"),
            (r"cfg C:\Users\alice\AppData\Roaming\Code\User\settings.json", "settings.json", "[PRIVATE_PATH_REDACTED]"),
        ]
        for raw, forbidden, expected in samples:
            out_rp = rp.redact_strict(raw)
            out_l3 = l3.safe_text(raw)
            self.assertNotIn(forbidden, out_rp, f"redact_strict leaked {forbidden!r}: {out_rp}")
            self.assertIn(expected, out_rp, f"redact_strict missing {expected!r}: {out_rp}")
            self.assertNotIn(forbidden, out_l3, f"safe_text leaked {forbidden!r}: {out_l3}")
            self.assertIn(expected, out_l3, f"safe_text missing {expected!r}: {out_l3}")
        # Must not over-eat words following a bare Windows home directory without trailing separator
        bare = rp.redact_strict(r"checked C:\Users\alice yesterday")
        self.assertEqual(bare, "checked <home> yesterday")


if __name__ == "__main__":
    unittest.main()
