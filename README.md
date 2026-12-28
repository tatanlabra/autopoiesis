# penta-agent

Sanitized public companion for the series **"Multi-agent work in three spoonfuls" (Parts I–V)** on [3cucharadas.cl](https://3cucharadas.cl).

This repository is **not** a dump of my private local control plane. It is the public, auditable, runnable companion: roles, routing contracts, handoff templates, and—starting in **v3.2 (Part V)**—the standalone runnable modules for **95% CI longitudinal migration monitoring**, **sandboxed in-memory DuckDB telemetry**, **fail-closed `PostToolUse` hooks**, **decoupled Layer 3 verbatim session recall + zero-dependency Rust scanner**, **bounded `<= 2 KB` project memory cards**, a **10-second synthetic demo**, and an **anonymized statistical verifier** that reproduces the published confidence intervals and sign test from Part V.

Current operating profile: **v3.2** (Part V: *Autopoiesis under quotas, traceable memory, and migrations on trial*).

---

## Try it in 10 seconds (zero API keys, zero Qdrant, zero private data)

```bash
git clone https://github.com/tatanlabra/penta-agent.git
cd penta-agent

# 1. End-to-end synthetic demo (fail-closed hooks, in-memory DuckDB, Layer 3 recall,
#    <= 2 KB memory cards, and 95% CI rollback_candidate detection — leaves 0 files behind)
python3 examples/demo_parte_v.py

# 2. Reproduce Part V published 95% CIs, Wilson interval, exact sign test (p = 0.001953),
#    and the automatic `rollback_candidate` verdict from anonymized numeric vectors
python3 examples/reproduce_part_v_stats.py
```

Both commands run out of the box on **Python 3.11+ stdlib only** and degrade gracefully if optional extras are absent:

```bash
# Optional: enable in-memory DuckDB SQL analytics (scripts/query_telemetry.py)
pip install -r requirements-optional.txt

# Optional: compile the zero-dependency Rust Layer 3 scanner (tools/layer3-fastscan)
cargo build --release --manifest-path tools/layer3-fastscan/Cargo.toml
```

---

## 1:1 Map to Part V (Figure 2 & Spoonfuls 1–3)

Every concept in Figure 2 of Part V maps directly to either a runnable module in this companion or an explicitly documented local-only boundary:

| Concept in Part V | Origin | Runnable path in `v3.2` | What to expect in your workflow |
|---|---|---|---|
| **95% CI longitudinal migration watch** | `penta-agent` native | `scripts/autopoiesis_longitudinal.py`, `specs/migrations-watch.json` | Treats every migration as a reversible trial; flags `rollback_candidate` automatically when idle speedup drops below `2.0x`. |
| **Sandboxed in-memory DuckDB analytics** | `penta-agent` native | `scripts/query_telemetry.py`, `specs/telemetry-views.sql`, `scripts/telemetry_provenance.py` | Queries canonical JSONL + monthly `.gz` rotations in RAM (`0` persistent `.duckdb` files), enforces `enable_external_access=false` + `lock_configuration=true` + single-`SELECT`. |
| **Fail-closed `PostToolUse` telemetry & 2-phase rotation** | `penta-agent` native | `scripts/record_tool_telemetry.py`, `scripts/rotate_memory_logs.sh`, `examples/hooks-telemetry-template.json` | Captures tool/command metadata (`0600` ledger, allowlisted binaries/subcommands, blocks glued secrets like `-pPASS` and bearer tokens, configurable `PENTA_SAFE_REPO_BUCKETS`). |
| **Layer 3 verbatim session recall + Rust accelerator** | Ported from `huggingface/funes` | `scripts/session_recall_layer3.py`, `scripts/redaction_primitives.py`, `tools/layer3-fastscan/` | Searches Claude/Codex/Gemini transcripts with inline base64 elision, balanced block quotas, character-offset drill-down, zero-LLM SimHash sketches, and optional Rust acceleration with 1-flag fallback (`PENTA_LAYER3_RUST_BIN=off`). |
| **Bounded `<= 2 KB` project memory cards & bi-temporal `superseded`** | MemGPT/Letta & Graphiti concepts | `examples/memory_blocks_compiler.py` | Compiles `< 2,048 B` UTF-8 Markdown startup cards with SHA-256 ledger fingerprint, bi-temporal `superseded` separation, and fail-closed secret scanning. |
| **Published statistics verification** | Statistical rigor (Miller 2024; Wilson 1927) | `examples/part_v_published_metrics.json`, `examples/reproduce_part_v_stats.py` | Recomputes exact Run 3 bootstrap 95% CIs (`1.92x [1.78, 2.24]`), Wilson 95% CI on `15/15` abstentions (`[0.7961, 1.0000]`), and exact sign test (`p = 0.001953`). |
| **Control plane contracts (from `v3.1`)** | `penta-agent` native | `AGENTS.md`, `router/*.yaml`, `playbooks/*.md`, `shared-references/*.md`, `skills/*/SKILL.md`, `scripts/agent/agy-bridge` | Role separation, anti-fragile model routing, drift observability, and sanitized external handoffs. |

---

## Adopt this in 15 minutes (Claude Code / Codex CLI / Gemini)

1. **Wire fail-closed telemetry (`5 min`):** copy the matching section from `examples/hooks-telemetry-template.json` into your agent's hook config, replace `<REPO_ROOT>`, and set `PENTA_SAFE_REPO_BUCKETS=your-repo-1,your-repo-2` (any other repo path is hashed opaquely).
2. **Query your own tool error rates without maintaining a DB (`3 min`):** install `duckdb` (`pip install -r requirements-optional.txt`) and run `python3 scripts/query_telemetry.py --root . --sql "SELECT * FROM v_command_error_rates_by_agent LIMIT 20"`.
3. **Search historical transcripts safely (`4 min`):** run `python3 scripts/session_recall_layer3.py scan "your error message" --oneline`. Every hit passes `redaction_primitives.py` + `scan_secret_literals.py` fail-closed before output.
4. **Put your own migrations on trial (`3 min`):** edit `specs/migrations-watch.json` with your own thresholds and rollback commands, and evaluate periodically with `scripts/autopoiesis_longitudinal.py`.

---

## Verification & test suites

Run the full public test and privacy gate locally:

```bash
python3 scripts/scan_secret_literals.py README.md examples memory playbooks router scripts shared-references skills specs tests tools/layer3-fastscan/src
bash -n scripts/agent/agy-bridge scripts/codex_mcp.sh scripts/rotate_memory_logs.sh
python3 tests/test_autopoiesis_longitudinal_public.py
python3 tests/test_layer3_rust_parity.py
python3 tests/test_telemetry_duckdb_and_hooks.py
python3 examples/demo_parte_v.py
python3 examples/reproduce_part_v_stats.py
```

*(Note: `test_telemetry_duckdb_and_hooks.py` requires `duckdb` installed; `test_layer3_rust_parity.py` requires compiling `tools/layer3-fastscan` first via `cargo build --release --manifest-path tools/layer3-fastscan/Cargo.toml`.)*

---

## What is intentionally excluded (public vs. private boundary)

Consistent with `v3.1`, this repository deliberately excludes:

- Secrets, tokens, `.env` files, SSH keys, cookies, credentials, and API keys.
- Local Codex, Claude, Gemini, VS Code, browser, or shell state and raw session transcripts (`3,702` private sessions).
- Private handoffs, runtime `memory/*.jsonl`, local traces, and provider quota cache files.
- Home paths, internal IPs, hostnames, Tailnet/VPN details, and private project names.
- The host-coupled Layer 1 vector/FTS5 indexer (`experience_memory.py`, wired to local Qdrant + Ollama + local paths) and desktop notifier/dashboard wiring. Its reusable redaction contract lives here in `scripts/redaction_primitives.py`, and its compact-card contract lives in `examples/memory_blocks_compiler.py`.

---

## Attribution & Boundary

Selected Layer 3 verbatim recall patterns (`elide_data_uris`, balanced block quotas, offset drill-down, and zero-LLM SimHash sketches) were adapted and reimplemented in Python/Rust from [huggingface/funes](https://github.com/huggingface/funes) (Apache-2.0 upstream open source; original concepts credited in Part V and module docstrings).

The thesis of `penta-agent` remains unchanged from `v3.1`, sharpened by Part V:

- **v3.1 corollary:** the system is allowed to fail and fall back; it is not allowed to do so silently.
- **v3.2 corollary:** a system evolves for real only when you design its measurements, confidence intervals, and rollback gates so they are allowed to prove your own migrations wrong.
