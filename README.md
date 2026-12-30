<div align="center">

# penta-agent

**Cybernetic control plane & Anti-Funes bi-temporal memory for multi-agent coding (Claude · Codex · Gemini)**

*Zero-LLM write admission · Append-only bi-temporal SQLite · Bounded `<= 2 KB` active card · Split-Conformal abstention (exploratory, default-OFF) · 95% CI & hardware RAPL energy gates*

[![Release](https://img.shields.io/badge/release-v3.4-0ea5e9?style=flat-square)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/python-3.11%2B%20stdlib%20core-3776ab?style=flat-square)](#30-second-reproducible-quickstart)
[![Rust](https://img.shields.io/badge/rust-2021%20(v3.2%20optional%2C%200%20deps)-ea580c?style=flat-square)](tools/layer3-fastscan)
[![License](https://img.shields.io/badge/license-MIT-10b981?style=flat-square)](LICENSE)
[![Methodology](https://img.shields.io/badge/verification-95%25%20CI%20%2B%20RAPL%20%2B%20Falsified%20Gates-6366f1?style=flat-square)](ARCHITECTURE.md)

<br/>

<img src="assets/architecture-v34.svg" alt="penta-agent v3.4 Cybernetic Control Plane and Anti-Funes Memory Architecture" width="100%"/>

</div>

---

Sanitized, auditable, runnable public companion for the engineering series on [**3cucharadas.cl**](https://3cucharadas.cl) (*Multi-agent work in three spoonfuls, Parts I–V*, and its empirical closure on **Rust, hardware energy, the scientific method, and agent memory built to forget**).

Most agent-memory and self-improvement stacks fail in one of three predictable ways:

1. **Goodhart self-improvement theater:** an agent declares its own patches "better" without paired confidence intervals or rollback rules.
2. **Borges's *Funes* pathology:** accumulating every log, trace, and superseded decision until contradictions drown retrieval — or paying 1–3 slow LLM calls on every single write.
3. **Uncalibrated hype rewrites:** migrating Python tooling to Rust based on raw microbenchmarks against unoptimized baselines, ignoring Amdahl's Law, hardware energy in Wh/month, and bilingual maintenance cost.

**`penta-agent v3.4`** treats every memory rule, model preference, and Rust migration as a **falsifiable scientific hypothesis**:
- **Deterministic Brooks-layer guards** (inspired by Rodney Brooks's subsumption architecture; `0` tokens, `< 150 ms`) enforce closed execution DAGs and fail-closed secret redaction.
- **Anti-Funes bi-temporal memory *(verified shadow track)*** uses an A-MAC-inspired deterministic 4-signal `0-LLM` gate (memory type, lexical novelty, traceability, recency; `1.83 ms` p95) over append-only bi-temporal SQLite (`t_valid`/`t_invalid` + `t_created`/`t_expired`) and compiles a bounded `<= 2,048 B` active memory card.
- **Hybrid local retrieval + Split-Conformal abstention *(exploratory module, gated OFF by default)*** pairs exact NumPy cosine similarity (`0.79 ms` on `9.02 MB`) with native-C SQLite FTS5 (`2.05 ms`) and finite-sample Bonferroni Split-Conformal gating—deliberately held off until a blind test gathers `>= 39–52` negative queries.
- **Self-falsifying empirical watch:** hardware **RAPL** (*Running Average Power Limit*, CPU-package and DRAM energy counters) and 95% CI longitudinal gates automatically flag `rollback_candidate` whenever a promoted optimization regresses—including our own prior `v3.2` Rust session scanner (`tools/layer3-fastscan`) at `1.92x < 2.0x`.

The memory stack is organized into three operational layers: **Layer 1** (bounded `<= 2 KB` active startup card), **Layer 2** (hybrid vector + lexical RAG), and **Layer 3** (verbatim session transcript recall with redaction and optional Rust acceleration).

---

## 30-Second Reproducible Quickstart

Zero API keys, zero Qdrant server, zero private data. Runs out of the box on **Python 3.11+ stdlib**:

```bash
git clone https://github.com/tatanlabra/penta-agent.git
cd penta-agent

# 1. End-to-end v3.4 cybernetic demo: Anti-Funes bi-temporal SQLite, LongMemEval-Penta (48 cases),
#    Brooks DAG closeout guard, Miller paired 95% CI diagnosis, and 10-migration watch (0 files left behind)
python3 examples/demo_v34_autopoiesis_memory.py

# 2. Reproduce every v3.4 Anti-Funes, hardware RAPL two-level audit, and Split-Conformal proof
python3 examples/reproduce_v34_rust_and_memory_benchmarks.py

# 3. Reproduce Part V published statistics (bootstrap 95% CIs, Wilson CI, sign test p = 0.001953)
python3 examples/demo_parte_v.py
python3 examples/reproduce_part_v_stats.py
```

Optional accelerators (strictly additive — everything above runs without them):

```bash
# Optional: enable in-memory DuckDB SQL views + exact NumPy/FTS5 Split-Conformal recall
pip install -r requirements-optional.txt

# Optional: compile the zero-dependency Rust Layer 3 verbatim scanner
cargo build --release --manifest-path tools/layer3-fastscan/Cargo.toml
```

---

## Why `penta-agent v3.4` vs. Existing Agent Memory Architectures

An honest **architectural comparison** across operational axes (no strawmen — external systems have real strengths for multi-tenant deployments and open-domain entity graphs). *Scope note:* external frameworks (**Mem0**, **Zep/Graphiti**, **Letta/MemGPT**, **A-MEM**) were **not** benchmarked head-to-head on our 48-case shadow suite, nor has `penta-agent v3.4` been evaluated on the full 500-question LongMemEval or LoCoMo benchmarks.

| Engineering Dimension | Naive Accumulation (*Funes*) | [`huggingface/funes`](https://github.com/huggingface/funes) | **Mem0** *(Chhikara 2025)* | **Zep / Graphiti** *(Rasmussen 2025)* | **Letta / MemGPT** *(Packer 2023)* | **A-MEM** *(Xu 2025)* | **`penta-agent v3.4`** *(this repo)* |
|---|---|---|---|---|---|---|---|
| **Write-path LLM token cost** | `0` tokens | `0` tokens | LLM call(s) per turn | LLM entity/edge extraction | LLM self-editing tool calls | LLM note/link synthesis | **`0` tokens** (A-MAC-inspired 4-signal gate: type, novelty, traceability, recency; `1.83 ms` p95) |
| **Bi-temporal contradictions & retroactive fixes** | None (old & new collide) | Verbatim log only | Overwrite / update | **Bi-temporal KG** (`t_valid` + `t_tx`, requires graph DB) | Agent self-editing tool calls (in-place) | Link evolution | **Append-only bi-temporal SQLite *(shadow track)*** (`t_valid`/`t_invalid` + `t_created`/`t_expired`, `0` servers) |
| **Hard startup context bound** | Unbounded | Pull on demand | Top-k variable | Subgraph variable | **Bounded core blocks** | Top-k variable | **Hard `<= 2,048 B` UTF-8 active memory card** (SHA-256 fingerprinted, separates falsified branches) |
| **Abstention mechanism** | None (`0%` abstention on benchmark) | Literal match | Fixed threshold | Graph/score cutoff | Model discretion | Fixed threshold | **Shadow Anti-Funes** (`100%` abstention on 48-case suite) + **Split-Conformal module** *(exploratory, gated OFF pending `>= 39–52` blind negatives)* |
| **Verbatim session forensic recall** | Raw grep | **Tiered verbatim + scrub** | Summarized | Episode nodes | Archival DB | Zettelkasten notes | **Layer 3 verbatim + prior `v3.2` optional Rust scanner** (ported patterns from `funes`; `PENTA_LAYER3_RUST_BIN=off` 1-flag fallback) |
| **Fail-closed secret & IP redaction** | None | Built-in scrub | App-level | App-level | App-level | None | **Multi-layer fail-closed** (`redaction_primitives.py` + `scan_secret_literals.py`, `0600` ledgers) |
| **Self-falsifying empirical watch** | None | None | External eval | External eval | External eval | External eval | **Built-in 95% CI watch + RAPL energy gates** (auto-flags `rollback_candidate`) |
| **Primary limitation** | Context noise & contradictions | No structured state/updates | Per-turn LLM write latency/cost | Graph DB & LLM ingestion cost | Relies on LLM edit reliability | LLM synthesis overhead | **No multi-hop entity graph; Anti-Funes in shadow track; single-user local scope** |
| **Where each fits best** | Zero setup | Drop-in transcript recall | Open-source self-hosted or managed cloud | Rich multi-hop entity graphs | Conversational persona memory | Dense academic note linking | **Local-first, auditable, low-token engineering workflows** |

---

## Verified Empirical Results (`v3.2` → `v3.4`)

Every number below is tied to a runnable verifier in `examples/` or `tests/` — **including negative and exploratory results**:

| Study / Benchmark | Observed Result | Uncertainty / Statistical Test | Epistemic Status | Reproducer |
|---|---|---|---|---|
| **LongMemEval-Penta v1** *(48 cases, 8 clusters: temporal updates `KU`, abstentions `ABS`, multi-session recall `MR`)* | **95.83%** Anti-Funes vs **39.58%** naive Funes (**+56.25 pp**); `ABS = 100%`, `KU = 100%`, **`MR = 87.5% vs 100%` (`-12.5 pp` strictness trade-off)** | Cluster-adjusted paired 95% CI: **`[+46.71, +65.79 pp]`**; A-MAC-inspired gate p95 **`1.83 ms`** | **Shadow benchmark verified** (not yet evaluated on full 500-case LongMemEval) | `scripts/evaluate_longmemeval_penta.py` |
| **Two-Level Python vs. Rust & Hardware RAPL Audit** *(13 local components)* | **0/4** new `v3.4` Rust prototypes promoted over optimized Python (archived; separate from prior `v3.2` `layer3-fastscan`); **8** Level-1 Python/PyArrow/DuckDB/arch fixes saved **`~195 Wh/mo`** & **`15.5 CPU-h/mo`** | Randomized complete blocks, 4,000-draw block bootstrap 95% CI, Holm-Bonferroni (`m=8` confirmatory contrasts; all promoted Level-1 `p_adj < 0.05`). Exact Rust crossover: **`+10.89 Wh/mo [8.24, 13.68]`** at `21,600 runs/mo` | Confirmatory (production Level 1 deployed; `v3.4` Rust prototypes archived) | `examples/reproduce_v34_rust_and_memory_benchmarks.py` |
| **Contextual Memory Autopsy & Split-Conformal Calibration** *(794 docs, 2,310 × 1,024 vectors = 9.02 MB)* | Exact NumPy **`0.79 ms`** vs HTTP vector DB `7.9 ms` (`10.1x`); SQLite FTS5 **`2.05 ms`**; full local engine **`9.66 ms`**; leave-one-out cross-validation (**LOOCV**) **`63.3% → 83.3%`** (`+20.0 pp`); `0/2` abstention on near-domain hard negatives | Permutation `p = 0.031` (dev); canonical paraphrases `-7.8 pp` (`p = 0.25`). Exact conformal math proves `n = 15` negatives yields `+inf` (needs **`>= 39`**, target blind holdout `130 pos + 52 neg`) | **Exploratory — gated OFF** until blind holdout | `scripts/recall_fts5_conformal.py` |
| **Longitudinal Watch (`v3.2`–`v3.4`)** *(10 migrations across 7 families)* | **9/10** `healthy`, **1/10** `rollback_candidate` (prior `v3.2` `layer3-fastscan` warm idle speedup `1.92x < 2.0x`) | Bootstrap 95% CI `[1.78, 2.24]`; exact sign test `p = 0.001953`; gold abstention Wilson 95% CI `[0.7961, 1.0000]` | Continuous production watch | `examples/reproduce_part_v_stats.py` |

---

## Repository Map

```text
penta-agent/
├── assets/architecture-v34.svg                  # Vector 4-plane cybernetic diagram
├── ARCHITECTURE.md                              # Cybernetic foundations (Ashby, von Foerster, Maturana/Varela) & RAPL math
├── CHANGELOG.md · CITATION.cff · SECURITY.md · CONTRIBUTING.md
├── evals/longmemeval-penta/v1/cases.jsonl       # 48-case bi-temporal & abstention benchmark (8 clusters)
├── examples/
│   ├── demo_v34_autopoiesis_memory.py           # 3-second stdlib demo of all 5 v3.4 upgrades
│   ├── reproduce_v34_rust_and_memory_benchmarks.py  # Verifies LongMemEval, RAPL crossover, and Conformal math
│   ├── v34_published_benchmarks.json            # Anonymized v3.4 empirical dataset
│   ├── demo_parte_v.py · reproduce_part_v_stats.py · part_v_published_metrics.json
│   └── memory_blocks_compiler.py · hooks-telemetry-template.json · handoff-template.md
├── scripts/
│   ├── anti_funes_shadow.py                     # Append-only bi-temporal SQLite + 0-LLM A-MAC + <= 2 KB card
│   ├── evaluate_longmemeval_penta.py            # Shared-retriever paired benchmark evaluator
│   ├── recall_fts5_conformal.py                 # Exact NumPy + SQLite FTS5 BM25 + joint Split-Conformal gate
│   ├── closeout_tree_guard.py                   # Brooks-layer < 1 ms DAG closeout validator + D2/SVG exporter
│   ├── model_self_diagnosis.py                  # Wilson + Miller paired clustered 95% CI model evaluator
│   ├── autopoiesis_longitudinal.py              # 10-migration longitudinal watch with auto rollback_candidate
│   ├── query_telemetry.py · record_tool_telemetry.py · telemetry_provenance.py · rotate_memory_logs.sh
│   ├── session_recall_layer3.py · redaction_primitives.py · scan_secret_literals.py
│   └── apply_github_repo_metadata.sh            # Reproducible gh CLI script for About / Homepage / Topics
├── specs/
│   ├── migrations-watch.json                    # 10 monitored migrations across 7 families
│   └── telemetry-views.sql                      # Sandboxed in-memory DuckDB views
├── tools/layer3-fastscan/                       # Zero-dependency Rust 2021 Layer 3 scanner
├── router/ · playbooks/ · shared-references/ · skills/
└── tests/
    ├── test_v34_superiority_suite.py            # Unified Python + compiled Rust superiority assertions
    ├── test_anti_funes_shadow.py · test_recall_fts5_conformal.py · test_closeout_tree_guard.py
    ├── test_model_self_diagnosis.py · test_autopoiesis_longitudinal_public.py
    └── test_layer3_rust_parity.py · test_telemetry_duckdb_and_hooks.py
```

---

## Full Verification Suite (Python + Rust + Privacy Gate)

```bash
# 1. Fail-closed secret & private-IP sweep across the entire repository
python3 scripts/scan_secret_literals.py README.md ARCHITECTURE.md CHANGELOG.md CITATION.cff SECURITY.md CONTRIBUTING.md examples evals memory playbooks router scripts shared-references skills specs tests tools/layer3-fastscan/src

# 2. Shell syntax verification (CLI handoff wrappers agy-bridge & codex_mcp, log rotation, metadata helper)
bash -n scripts/agent/agy-bridge scripts/codex_mcp.sh scripts/rotate_memory_logs.sh scripts/apply_github_repo_metadata.sh

# 3. Compile zero-dependency Rust Layer 3 scanner (optional but recommended)
cargo build --release --manifest-path tools/layer3-fastscan/Cargo.toml

# 4. Run full Python + Rust test suites and reproducible benchmarks
pytest -q tests/
python3 tests/test_v34_superiority_suite.py
python3 tests/test_autopoiesis_longitudinal_public.py
python3 tests/test_layer3_rust_parity.py
python3 tests/test_telemetry_duckdb_and_hooks.py
python3 examples/demo_v34_autopoiesis_memory.py
python3 examples/reproduce_v34_rust_and_memory_benchmarks.py
python3 examples/demo_parte_v.py
python3 examples/reproduce_part_v_stats.py
```

---

## Public vs. Private Boundary & Attribution

This repository is exported exclusively through an allowlist-driven, fail-closed privacy gate (`0` secrets, `0` personal paths, `0` internal hostnames, `0` private transcripts). Host-coupled local wiring (Qdrant/Ollama daemon units, desktop notifications, private handoffs, and provider credential files) intentionally remains outside this companion.

- Selected Layer 3 verbatim recall patterns (`elide_data_uris`, balanced block quotas, offset drill-down, zero-LLM SimHash sketches) were adapted in Python/Rust from [huggingface/funes](https://github.com/huggingface/funes) (Apache-2.0).
- Conceptual foundations and benchmark methodology draw on Ashby (1956), Maturana & Varela (1980), Brooks (1986), von Foerster (2003), Thompson (2007, retention/protention time-consciousness), Shafer & Vovk (2007), Angelopoulos & Bates (2023), Packer et al. / MemGPT (2023), Miller (2024), Wu et al. / LongMemEval (2024), Chhikara et al. / Mem0 (2025), Rasmussen et al. / Zep (2025), Xu et al. / A-MEM (2025), and Zhang et al. / A-MAC (2026). See [ARCHITECTURE.md](ARCHITECTURE.md) and [CITATION.cff](CITATION.cff).

> **v3.1 corollary:** the system is allowed to fail and fall back; it is not allowed to do so silently.  
> **v3.2 corollary:** a system evolves for real only when its confidence intervals and rollback gates are allowed to prove your own migrations wrong.  
> **v3.4 corollary:** an agent memory becomes trustworthy when forgetting, contradicting, and abstaining are deterministic, auditable, and cheaper than guessing.
