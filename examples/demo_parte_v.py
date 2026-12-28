#!/usr/bin/env python3
"""One-command synthetic demo for Part V of the penta-agent series (< 10 seconds).

Runs completely inside a temporary directory — leaves zero runtime files and zero `.duckdb`
files in your repository, requires zero API keys, and degrades gracefully when optional
extras (`duckdb`, `cargo` / Rust binary) are not installed.

Demonstrates all five mechanisms documented in Part V:
1. Fail-closed PostToolUse telemetry (`scripts/record_tool_telemetry.py`) blocking glued secrets.
2. Sandboxed in-memory DuckDB SQL (`scripts/query_telemetry.py` + `specs/telemetry-views.sql`).
3. Layer 3 verbatim session search with base64 elision & fail-closed redaction
   (`scripts/session_recall_layer3.py` + optional Rust parity via `tools/layer3-fastscan`).
4. Bounded <= 2,048-byte project memory cards (`examples/memory_blocks_compiler.py`).
5. 95% CI longitudinal migration watch triggering `rollback_candidate`
   (`scripts/autopoiesis_longitudinal.py` + `specs/migrations-watch.json`).
"""
from __future__ import annotations

import gzip
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
EXAMPLES_DIR = REPO_ROOT / "examples"
for p in (SCRIPTS_DIR, EXAMPLES_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import autopoiesis_longitudinal as al  # noqa: E402
import memory_blocks_compiler as mbc  # noqa: E402
import record_tool_telemetry as rtt  # noqa: E402
import session_recall_layer3 as l3  # noqa: E402


def _banner(idx: int, title: str) -> None:
    print(f"\n[{idx}/5] {title}")
    print("-" * (len(title) + 6))


def demo_step_1_hooks(tmp: Path) -> dict[str, Any]:
    _banner(1, "Fail-closed PostToolUse telemetry (record_tool_telemetry.py)")
    mem_dir = tmp / "memory"
    mem_dir.mkdir(parents=True, exist_ok=True)

    safe_sig, safe_sec = rtt.sanitize_command_allowlist("git status --short")
    bad_cmd = "sshpass -pSUPERSECRET99 ssh ops@10.0.0.5"
    bad_sig, bad_sec = rtt.sanitize_command_allowlist(bad_cmd)
    bearer_cmd = "curl -H 'Authorization: Bearer " + "sk-" + "demo1234567890abcdef' https://api.example.org"
    bearer_sig, bearer_sec = rtt.sanitize_command_allowlist(bearer_cmd)

    assert not safe_sec and safe_sig == "git status"
    assert bad_sec and bad_sig == "[redacted:secret]"
    assert bearer_sec and bearer_sig == "[redacted:secret]"

    # Run actual hook CLI on synthetic payload
    payload = json.dumps({
        "conversationId": "demo-conv-01",
        "stepIdx": 1,
        "cwd": str(REPO_ROOT),
        "toolCall": {"id": "tc-1", "name": "run_command", "args": {"CommandLine": bad_cmd}},
    })
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "record_tool_telemetry.py"), "--agent", "agy", "--root", str(tmp)],
        input=payload,
        text=True,
        capture_output=True,
        check=True,
    )
    ledger = mem_dir / "tool-telemetry.jsonl"
    row = json.loads(ledger.read_text(encoding="utf-8").strip())
    assert "SUPERSECRET99" not in ledger.read_text(encoding="utf-8")
    assert row["command_signature"] == "[redacted:secret]"
    assert row["command"] is None
    assert oct(ledger.stat().st_mode & 0o777) == "0o600"

    print(f"  Safe command allowlisted : 'git status --short' -> '{safe_sig}' (secret={safe_sec})")
    print(f"  Glued secret blocked     : '{bad_cmd[:22]}...' -> '{bad_sig}' (secret={bad_sec})")
    print(f"  Bearer token blocked     : 'curl -H ... Bearer sk-...' -> '{bearer_sig}' (secret={bearer_sec})")
    print(f"  Isolated ledger mode     : 0600, opaque session_id={row['session_id']}, stdout={proc.stdout.strip()}")
    return {"ok": True, "ledger_mode": "0600"}


def demo_step_2_duckdb(tmp: Path) -> dict[str, Any]:
    _banner(2, "Sandboxed in-memory DuckDB SQL (query_telemetry.py + telemetry-views.sql)")
    if importlib.util.find_spec("duckdb") is None:
        print("  SKIPPED (graceful degradation): `duckdb` Python package is not installed.")
        print("  To enable SQL analytics, run: pip install -r requirements-optional.txt")
        return {"ok": True, "skipped": True, "reason": "duckdb_not_installed"}

    import query_telemetry as qt  # noqa: PLC0415

    mem_dir = tmp / "memory"
    mem_dir.mkdir(parents=True, exist_ok=True)

    # Seed operational + synthetic eval-harness events + a monthly .YYYYMM.gz rotation
    (mem_dir / "experience-events.jsonl").write_text(
        "\n".join([
            json.dumps({"event_id": "e1", "timestamp": "2026-12-27T10:00:00Z", "agent": "claude", "event_type": "tool_use", "status": "success", "exit_code": 0, "tool_name": "Bash", "command_signature": "pytest", "strategy_key": "exec:pytest"}),
            json.dumps({"event_id": "e2", "timestamp": "2026-12-27T10:01:00Z", "agent": "claude", "event_type": "tool_use", "status": "failure", "exit_code": 1, "tool_name": "Bash", "command_signature": "cargo build", "strategy_key": "exec:cargo build"}),
            json.dumps({"event_id": "e3", "timestamp": "2026-12-27T10:02:00Z", "agent": "codex", "event_type": "tool_use", "status": "failure", "exit_code": 1, "tool_name": "Bash", "command_signature": "pytest", "strategy_key": "exec:pytest", "operational_usage": False, "source": "eval_harness"}),
        ]) + "\n",
        encoding="utf-8",
    )
    with gzip.open(mem_dir / "experience-events.jsonl.202611.gz", "wt", encoding="utf-8") as gz:
        gz.write(json.dumps({"event_id": "e0", "timestamp": "2026-11-20T09:00:00Z", "agent": "claude", "event_type": "tool_use", "status": "success", "exit_code": 0, "tool_name": "Bash", "command_signature": "git status", "strategy_key": "exec:git status"}) + "\n")

    con, _meta = qt.open_telemetry_connection(root=tmp)
    try:
        cols, rows, _trunc = qt.execute_readonly_sql(
            con,
            "SELECT agent, ledger_origin, total_events, successes, failures, error_rate_pct "
            "FROM v_command_error_rates_by_agent ORDER BY agent",
        )
        by_agent = {r[0]: dict(zip(cols, r)) for r in rows}
        assert "claude" in by_agent and by_agent["claude"]["total_events"] == 3, f"Expected 3 claude rows (2 live + 1 .gz), got {by_agent}"
        assert by_agent["claude"]["failures"] == 1
        assert "codex" not in by_agent, f"Synthetic eval_harness event must be excluded, got {by_agent}"
        assert "agy" in by_agent and by_agent["agy"]["ledger_origin"] == "tool_telemetry"
        # Prove external access is locked down (cannot read host files via SQL)
        blocked_ext = False
        try:
            qt.execute_readonly_sql(con, "SELECT * FROM read_text('/etc/hostname')")
        except Exception:
            blocked_ext = True
        assert blocked_ext, "enable_external_access=false must block read_text"
    finally:
        con.close()

    duckdb_files = list(tmp.rglob("*.duckdb"))
    assert len(duckdb_files) == 0, "Zero persistent .duckdb files allowed"
    print(f"  Operational rows (incl. .202611.gz archive, excluding synthetic eval_harness):")
    for ag, rec in by_agent.items():
        print(f"    - agent={ag} origin={rec['ledger_origin']} total={rec['total_events']} ok={rec['successes']} fail={rec['failures']} err_pct={rec['error_rate_pct']}")
    print(f"  Sandbox check: read_text('/etc/hostname') blocked={blocked_ext}, persistent .duckdb files={len(duckdb_files)}")
    return {"ok": True, "skipped": False, "rows": rows, "blocked_ext": blocked_ext}


def demo_step_3_layer3(tmp: Path) -> dict[str, Any]:
    _banner(3, "Layer 3 verbatim recall + base64 elision + optional Rust parity")
    c_dir = tmp / "sessions" / "claude" / "demo"
    x_dir = tmp / "sessions" / "codex" / "2026"
    g_dir = tmp / "sessions" / "gemini" / "conv-1" / ".system_generated" / "logs"
    for d in (c_dir, x_dir, g_dir):
        d.mkdir(parents=True, exist_ok=True)

    fake_tok = "ghp_" + "DemoTokenValue1234567890abcd"
    (c_dir / "s1.jsonl").write_text(
        json.dumps({
            "type": "assistant",
            "timestamp": "2026-12-27T11:00:00Z",
            "message": {"content": [{"type": "text", "text": f"Found DuckDB lock error on 100.64.0.42 with token={fake_tok} and data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAY="}]},
        }) + "\n",
        encoding="utf-8",
    )
    (x_dir / "s2.jsonl").write_text(
        json.dumps({
            "type": "response_item",
            "timestamp": "2026-12-27T11:05:00Z",
            "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Confirmed DuckDB lock fix in Codex."}]},
        }) + "\n",
        encoding="utf-8",
    )

    orig_bin = os.environ.get("PENTA_LAYER3_RUST_BIN")
    try:
        os.environ["PENTA_LAYER3_RUST_BIN"] = "off"
        py_res = l3.scan_sessions(
            "DuckDB lock",
            limit=10,
            oneline=True,
            claude_root=tmp / "sessions" / "claude",
            codex_root=tmp / "sessions" / "codex",
            gemini_root=tmp / "sessions" / "gemini",
        )
        blob = json.dumps(py_res, ensure_ascii=False)
        assert len(py_res["hits"]) == 2
        assert fake_tok not in blob and "100.64.0.42" not in blob
        assert "[elided]" in blob

        rust_bin = REPO_ROOT / "tools" / "layer3-fastscan" / "target" / "release" / "layer3-fastscan"
        rust_status = "not_built"
        if rust_bin.is_file():
            os.environ["PENTA_LAYER3_RUST_BIN"] = str(rust_bin)
            rs_res = l3.scan_sessions(
                "DuckDB lock",
                limit=10,
                oneline=True,
                claude_root=tmp / "sessions" / "claude",
                codex_root=tmp / "sessions" / "codex",
                gemini_root=tmp / "sessions" / "gemini",
            )
            assert rs_res["backend"] == "rust"
            py_norm = sorted(
                ({k: v for k, v in h.items() if k != "backend"} for h in py_res["hits"]),
                key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False),
            )
            rs_norm = sorted(
                ({k: v for k, v in h.items() if k != "backend"} for h in rs_res["hits"]),
                key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False),
            )
            assert py_norm == rs_norm, f"Rust/Python hit mismatch: {py_norm!r} != {rs_norm!r}"
            rust_status = "verified_exact_parity"
        else:
            cargo_hint = "cargo build --release --manifest-path tools/layer3-fastscan/Cargo.toml"
            rust_status = f"skipped (build optional Rust scanner with: {cargo_hint})"
    finally:
        if orig_bin is None:
            os.environ.pop("PENTA_LAYER3_RUST_BIN", None)
        else:
            os.environ["PENTA_LAYER3_RUST_BIN"] = orig_bin

    print(f"  Python backend hits      : {len(py_res['hits'])}/2, base64 elided=True, secret+IP redacted=True")
    print(f"  Rust accelerator status  : {rust_status}")
    return {"ok": True, "hits": len(py_res["hits"]), "rust_status": rust_status}


def demo_step_4_memory_blocks() -> dict[str, Any]:
    _banner(4, "Bounded <= 2,048 B project memory cards (examples/memory_blocks_compiler.py)")
    events = [
        {"id": "d1", "project": "demo-app", "valid_from": "2026-11-01", "summary": "Use materialized .duckdb warehouse for all telemetry."},
        {"id": "d2", "project": "demo-app", "valid_from": "2026-12-27", "supersedes_id": "d1", "summary": "Use sandboxed in-memory DuckDB with zero persistent .duckdb files."},
        {"id": "i1", "project": "demo-app", "valid_from": "2026-12-27", "summary": "Gate invariant: PostToolUse hook p95 < 100 ms and fail-closed redaction."},
        {"id": "other", "project": "unrelated-repo", "valid_from": "2026-12-27", "summary": "Must never bleed into demo-app card."},
    ]
    card = mbc.compile_project_block("demo-app", events)
    assert card["bytes_utf8"] <= 2048
    assert "unrelated-repo" not in card["markdown"]
    assert "(superseded)" in card["markdown"]
    print(f"  Compiled card for `demo-app`: {card['bytes_utf8']} / {card['max_bytes']} bytes UTF-8, sha256={card['ledger_sha256']}")
    print(f"  Counts: {card['counts']} (bi-temporal `superseded` separated cleanly)")
    return {"ok": True, "bytes": card["bytes_utf8"]}


def demo_step_5_longitudinal() -> dict[str, Any]:
    _banner(5, "95% CI longitudinal migration watch (autopoiesis_longitudinal.py)")
    spec = json.loads((REPO_ROOT / "specs" / "migrations-watch.json").read_text(encoding="utf-8"))
    capa3_item = next(m for m in spec["migrations"] if m["id"] == "capa3_rust_fastscan")
    now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)

    cold_row = {
        "schema_version": 1,
        "recorded_at": "2026-12-27T10:00:00Z",
        "host_idle": True,
        "capa3": {
            "n_queries": 10,
            "rust_backend_verified_all": True,
            "exact_hit_parity_all": True,
            "median_speedup": 3.12,
            "bootstrap_95ci_median_speedup": [2.64, 3.78],
        },
    }
    warm_row = {
        "schema_version": 1,
        "recorded_at": "2026-12-28T00:51:46Z",
        "host_idle": True,
        "capa3": {
            "n_queries": 10,
            "rust_backend_verified_all": True,
            "exact_hit_parity_all": True,
            "median_speedup": 1.92,
            "bootstrap_95ci_median_speedup": [1.78, 2.24],
        },
    }
    v_cold = al._eval_capa3(capa3_item, [cold_row], now)
    v_warm = al._eval_capa3(capa3_item, [cold_row, warm_row], now)
    assert v_cold["state"] == "healthy"
    assert v_warm["state"] == "rollback_candidate"
    print(f"  Run 1 (cold 3.12x [2.64, 3.78]) -> state={v_cold['state']} ({v_cold['reason']})")
    print(f"  Run 3 (warm 1.92x [1.78, 2.24]) -> state={v_warm['state']} ({v_warm['reason']})")
    return {"ok": True, "cold": v_cold["state"], "warm": v_warm["state"]}


def main() -> int:
    t0 = time.perf_counter()
    print("=== penta-agent v3.2 — Part V 1-Command Reproducible Demo ===")
    with tempfile.TemporaryDirectory(prefix="penta_demo_v32_") as td:
        tmp = Path(td)
        results = [
            ("hooks", demo_step_1_hooks(tmp)),
            ("duckdb", demo_step_2_duckdb(tmp)),
            ("layer3", demo_step_3_layer3(tmp)),
            ("memory_blocks", demo_step_4_memory_blocks()),
            ("longitudinal", demo_step_5_longitudinal()),
        ]
    elapsed = time.perf_counter() - t0
    skipped = [name for name, res in results if res.get("skipped")]
    executed = len(results) - len(skipped)
    if skipped:
        print(
            f"\nDEMO COMPLETE in {elapsed:.2f} s: {executed}/{len(results)} checks executed & passed, "
            f"{len(skipped)} skipped ({', '.join(skipped)} optional; zero files written to repo)."
        )
    else:
        print(f"\nALL {len(results)}/{len(results)} DEMO CHECKS EXECUTED & PASSED in {elapsed:.2f} s (zero files written to repo).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
