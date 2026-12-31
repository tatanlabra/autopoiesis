<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo-autopoiesis-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/logo-autopoiesis-light.svg">
  <img alt="Autopoiesis — Operational Closure, Bi-Temporal Memory, and Falsifiable Verification for Multi-Agent Systems" src="assets/logo-autopoiesis-light.svg" width="720">
</picture>

**Operational Closure, Bi-Temporal Memory, and Falsifiable Verification for Multi-Agent Systems**

*Formerly `penta-agent` · Coupled `{Human Authority + Brooks Guards + Agent Trident (Claude · Codex · Gemini) + Repo}`*

[![Release](https://img.shields.io/badge/release-v3.4.3-0ea5e9?style=flat-square)](https://github.com/tatanlabra/autopoiesis/releases/tag/v3.4.3)
[![Python](https://img.shields.io/badge/python-3.11%2B%20stdlib%20core-3776ab?style=flat-square)](#30-second-reproducible-quickstart)
[![Rust](https://img.shields.io/badge/rust-2021%20(v3.2%20optional%2C%200%20deps)-ea580c?style=flat-square)](tools/layer3-fastscan)
[![License](https://img.shields.io/badge/license-MIT-10b981?style=flat-square)](LICENSE)
[![Methodology](https://img.shields.io/badge/verification-95%25%20CI%20%2B%20RAPL%20%2B%20Falsified%20Gates-6366f1?style=flat-square)](ARCHITECTURE.md)

<br/>

<img src="assets/architecture-v34.svg" alt="Autopoiesis v3.4 Operational Closure, Bi-Temporal Memory, and Falsifiable Verification Architecture" width="100%"/>

</div>

---

Sanitized, auditable, runnable public companion (`github.com/tatanlabra/autopoiesis`, formerly `tatanlabra/penta-agent`) for the engineering series on [**3cucharadas.cl**](https://3cucharadas.cl) (*Multi-agent work in three spoonfuls, Parts I–V*, and its empirical closure on **Rust, hardware energy, the scientific method, and agent memory built to forget**).

> **Scientific honesty up front (why *Autopoiesis* — and what it does *not* claim):** Drawing on 22 primary cybernetic, enactive, and agent-memory works (Maturana & Varela 1980; Ashby 1956; von Foerster 2003; Thompson 2007; Di Paolo 2005; Yolles 2026), an isolated LLM is **heteropoietic** — exhibiting what Yolles (2026) interprets as *borrowed closure*, not biological autopoiesis or Luhmannian *re-entry*. In **Autopoiesis**, *operational closure* is used strictly as an **engineering analogy** for a closed verification loop across the coupled system **`{Human Authority + Deterministic Brooks Guards + Agent Trident + Versioned Repository}`**, where every model output remains an unverified candidate until cleared by an external oracle.

Most agent-memory and self-improvement stacks fail in one of three predictable ways:

1. **Goodhart self-improvement theater:** an agent declares its own patches "better" without paired confidence intervals or rollback rules.
2. **Borges's *Funes* pathology ("dead storage" fallacy):** accumulating every log, trace, and superseded decision until contradictions drown retrieval — or paying 1–3 slow LLM calls on every single write instead of promoting only stable *eigenbehaviors* (`x* = f(x*)`, von Foerster 2003).
3. **Uncalibrated hype rewrites:** migrating Python tooling to Rust based on raw microbenchmarks against unoptimized baselines, ignoring Amdahl's Law, hardware energy in Wh/month, and bilingual maintenance cost.

**`Autopoiesis v3.4`** treats every memory rule, model preference, and Rust migration as a **falsifiable scientific hypothesis**:
- **Cause-controlled Brooks-layer guards** (Ashby 1956 `S.12/3` `D → R → T` + Brooks 1986 subsumption; `0` tokens, `< 150 ms`) enforce fail-closed secret redaction and closed execution DAGs before lethal or irreversible errors occur.
- **Anti-Funes bi-temporal memory *(verified shadow track)*** combines a selective admission membrane (Maturana & Varela 1980; A-MAC-inspired 4-signal `0-LLM` gate: type, lexical novelty, traceability, recency; `1.83 ms` p95), append-only bi-temporal SQLite (`t_valid`/`t_invalid` + `t_created`/`t_expired`), and a Husserl/Thompson-inspired bounded `<= 2,048 B` active memory card retaining both active invariants and *failed protentions* (`[-]`).
- **Hybrid local retrieval + Split-Conformal abstention *(exploratory module, gated OFF by default)*** pairs exact NumPy cosine similarity (`0.79 ms` on `9.02 MB`) with native-C SQLite FTS5 (`2.05 ms`) and finite-sample Bonferroni Split-Conformal gating—requiring `>= 39` negative calibration queries (under exchangeability) for a finite 5% joint threshold, and deliberately held off until an independent blind validation set gathers `130` positive and `52` negative queries.
- **Second-order viability watch:** guided by Ashby's Law of Requisite Variety (`V(O) ≥ V(D) − V(R)`) and Di Paolo's adaptivity around the boundary `∂η` of Ashby's acceptable state set `η`, hardware **RAPL** (*Running Average Power Limit*, CPU-package and DRAM energy counters) and 95% CI longitudinal gates automatically flag `rollback_candidate` (without silent self-mutating rollbacks) whenever a promoted optimization regresses—including our own prior `v3.2` Rust session scanner (`tools/layer3-fastscan`) at `1.92x < 2.0x`.

The memory stack mirrors Husserl/Thompson's three temporal modes: **Layer 1 / Retention** (bounded `<= 2 KB` active startup card), **Layer 2 / Reminiscence** (hybrid vector + lexical RAG), and **Layer 3 / Verbatim Forensics** (on-demand session transcript recall with redaction and optional Rust acceleration), governed by **Protention** (`ROJO → VERDE` falsifiable contracts).

---

## 30-Second Reproducible Quickstart

<p align="center">
  <img src="assets/demo-v34-terminal.svg" alt="Autopoiesis v3.4.3 — Live CLI Verification and 3-Level Workspace Bootstrap" width="100%"/>
  <br/>
  <sub><em>Vector terminal demo (13 KB) generated deterministically from real CLI runs via <code>scripts/render_terminal_demo_svg.py</code> · respects <code>prefers-reduced-motion</code>.</em></sub>
</p>

Zero API keys, zero Qdrant server, zero private data. Runs out of the box on **Python 3.11+ stdlib**:

```bash
git clone https://github.com/tatanlabra/autopoiesis.git
cd autopoiesis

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

## Adopt in Your Own Project (5-Minute Agent-Assisted Integration)

Want to use these guardrails and Anti-Funes memory inside **your own repository** (with Claude Code, Codex, Antigravity, Cursor, or Copilot)? `scripts/init_workspace.py` installs a self-contained, reversible `.autopoiesis/` folder using **dry-run by default** and an end-to-end `--verify` smoke test:

```bash
# 1. Preview without touching any file (Level 1: Guards, Level 2: + Anti-Funes Memory, Level 3: + Telemetry & 95% CI)
python3 ../autopoiesis/scripts/init_workspace.py --target . --level 2 --write-agent-rules AGENTS.md

# 2. Apply and verify (2-step rollback: back up .autopoiesis/memory/ if needed, delete .autopoiesis/, and remove the delimited block in AGENTS.md)
python3 ../autopoiesis/scripts/init_workspace.py --target . --level 2 --write-agent-rules AGENTS.md --apply --verify
```

Or hand the full copy-paste integration prompt (English + collapsible Spanish version for `3cucharadas.cl` readers) directly to your coding agent: **[`docs/INTEGRATION_PROMPT.md`](docs/INTEGRATION_PROMPT.md)**.

### Platform & OS Compatibility

| Component | Linux / WSL2 | macOS | Windows Native (PowerShell) | Verification Basis |
|---|---|---|---|---|
| **v3.4 Core Python CLIs & Bootstrap** (`init_workspace`, `anti_funes_shadow`, `closeout_tree_guard`, `model_self_diagnosis`, `scan_secret_literals`, `demo_v34`, `reproduce_v34`) | **Verified** | **Expected (POSIX stdlib)** | **Expected (stdlib)** | Pure Python 3.11+ stdlib (`sqlite3`, `pathlib`, `json`); live-verified on Linux |
| **Portable Telemetry & Redaction** (`record_tool_telemetry`, `query_telemetry`, `redaction_primitives`, `session_recall_layer3`) | **Verified** (`fcntl`) | **Expected (POSIX `fcntl`)** | **Fallback implemented (`msvcrt` + `C:\Users\` redaction; pending native validation)** | Live-verified on Linux; non-POSIX `msvcrt`/no-`fcntl` path & Windows path redaction verified via unit simulation on Linux *(native macOS/Windows CI runners pending)* |
| **Optional Rust Scanner** (`tools/layer3-fastscan`) | **Verified** | **Expected** (`cargo build --release`) | **Expected** (`cargo build --release`) | Zero-dependency Rust 2021 crate; compiled & tested on Linux |
| **POSIX Shell Wrappers** (`scripts/*.sh`, `rotate_memory_logs.sh`) | **Verified** | **Partial** (`flock` requires Homebrew `util-linux`) | **WSL2 / Git Bash only** | POSIX Bash + `flock`; not required for Python Level 1–3 workflows |

---

## Why `Autopoiesis v3.4` vs. Existing Agent Memory Architectures

An honest **architectural comparison** across operational axes (no strawmen — external systems have real strengths for multi-tenant deployments and open-domain entity graphs). *Scope note:* external frameworks (**Mem0**, **Zep/Graphiti**, **Letta/MemGPT**, **A-MEM**) were **not** benchmarked head-to-head on our 48-case shadow suite, nor has `Autopoiesis v3.4` been evaluated on the full 500-question LongMemEval or LoCoMo benchmarks.

| Engineering Dimension | Naive Accumulation (*Funes*) | [`huggingface/funes`](https://github.com/huggingface/funes) | **Mem0** *(Chhikara 2025)* | **Zep / Graphiti** *(Rasmussen 2025)* | **Letta / MemGPT** *(Packer 2023)* | **A-MEM** *(Xu 2025)* | **`Autopoiesis v3.4`** *(this repo)* |
|---|---|---|---|---|---|---|---|
| **Write-path LLM token cost** | `0` tokens | `0` tokens | LLM call(s) per turn | LLM entity/edge extraction | LLM self-editing tool calls | LLM note/link synthesis | **`0` tokens** (A-MAC-inspired 4-signal gate: type, novelty, traceability, recency; `1.83 ms` p95) |
| **Bi-temporal contradictions & retroactive fixes** | None (old & new collide) | Verbatim log only | Overwrite / update | **Bi-temporal KG** (`t_valid` + `t_tx`, requires graph DB) | Agent self-editing tool calls (in-place) | Link evolution | **Append-only bi-temporal SQLite *(shadow track)*** (`t_valid`/`t_invalid` + `t_created`/`t_expired`, `0` servers) |
| **Hard startup context bound** | Unbounded | Pull on demand | Top-k variable | Subgraph variable | **Bounded core blocks** | Top-k variable | **Hard `<= 2,048 B` UTF-8 active memory card** (`anti_funes_shadow.py` separates falsified branches; `memory_blocks_compiler.py` adds SHA-256 fingerprint) |
| **Abstention mechanism** | None (`0%` abstention on `16` ABS cases) | Literal match | Fixed threshold | Graph/score cutoff | Model discretion | Fixed threshold | **Shadow Anti-Funes** (`100%` abstention on `16/16` negative ABS cases within the 48-case shadow suite) + **Split-Conformal module** *(exploratory, gated OFF pending `>= 39` calib. / `52` blind negatives)* |
| **Verbatim session forensic recall** | Raw grep | **Tiered verbatim + scrub** | Summarized | Episode nodes | Archival DB | Zettelkasten notes | **Layer 3 verbatim + prior `v3.2` optional Rust scanner** (ported patterns from `funes`; `PENTA_LAYER3_RUST_BIN=off` 1-flag fallback) |
| **Fail-closed secret & IP redaction** | None | Built-in scrub | App-level | App-level | App-level | None | **Multi-layer fail-closed** (`redaction_primitives.py` + `scan_secret_literals.py`, `0600` ledgers) |
| **Self-falsifying empirical watch** | None | None | External eval | External eval | External eval | External eval | **Built-in 95% CI watch + RAPL energy gates** (auto-flags `rollback_candidate`) |
| **Primary limitation** | Context noise & contradictions | No structured state/updates | Per-turn LLM write latency/cost | Graph DB & LLM ingestion cost | Relies on LLM edit reliability | LLM synthesis overhead | **No multi-hop entity graph; Anti-Funes in shadow track; single-user local scope** |
| **Where each fits best** | Zero setup | Drop-in transcript recall | Open-source self-hosted or managed cloud | Rich multi-hop entity graphs | Conversational persona memory | Dense academic note linking | **Local-first, auditable, low-token engineering workflows** |

---

## Verified Empirical Results (`v3.2` → `v3.4`)

Every number below is tied to a runnable verifier in `examples/` or `tests/` — **including negative and exploratory results**, with exact reproducibility scope labeled explicitly:

| Study / Benchmark | Observed Result | Uncertainty / Statistical Test | Reproducibility & Epistemic Scope | Verifier |
|---|---|---|---|---|
| **LongMemEval-Penta v1** *(48 cases, 8 clusters: temporal updates `KU`, abstentions `ABS`, multi-session recall `MR`)* | **95.83%** Anti-Funes vs **39.58%** naive Funes (**+56.25 pp**); `ABS = 100%` (`16/16`), `KU = 100%` (`16/16`), **`MR = 87.5% vs 100%` (`-12.5 pp` strictness trade-off)** | Cluster-adjusted paired 95% CI: **`[+46.71, +65.79 pp]`**; A-MAC-inspired gate p95 **`1.83 ms`** | **Live re-executed shadow benchmark** (not yet evaluated on full 500-case LongMemEval) | `scripts/evaluate_longmemeval_penta.py` |
| **Two-Level Python vs. Rust & Hardware RAPL Audit** *(13 local components)* | **0/4** new `v3.4` Rust prototypes promoted over optimized Python (archived; separate from prior `v3.2` `layer3-fastscan`); **8** Level-1 Python/PyArrow/DuckDB/arch fixes saved **`~195 Wh/mo`** & **`15.5 CPU-h/mo`** | Randomized complete blocks, 4,000-draw block bootstrap 95% CI, Holm-Bonferroni (`m=8` confirmatory contrasts; all promoted Level-1 `p_adj < 0.05`). Exact Rust crossover: **`+10.89 Wh/mo [8.24, 13.68]`** at `21,600 runs/mo` | **Published dataset & decision-rule consistency check** (live RAPL energy counters & bootstrap require the original host; confirmatory Level 1 deployed locally) | `examples/reproduce_v34_rust_and_memory_benchmarks.py` |
| **Contextual Memory Autopsy & Split-Conformal Calibration** *(794 docs, 2,310 × 1,024 vectors = 9.02 MB)* | Exact NumPy **`0.79 ms`** vs HTTP vector DB `7.9 ms` (`10.1x`); SQLite FTS5 **`2.05 ms`**; full local engine **`9.66 ms`**; leave-one-out cross-validation (**LOOCV**) **`63.3% → 83.3%`** (`+20.0 pp`); `0/2` abstention on near-domain hard negatives | Permutation `p = 0.031` (dev); canonical paraphrases `-7.8 pp` (`p = 0.25`). Exact conformal math proves `n = 15` negatives yields `+inf` (minimum `n >= 39` under exchangeability; target blind holdout `130 pos + 52 neg`) | **Conformal math live re-executed; retrieval metrics exploratory — gated OFF** until independent blind holdout | `scripts/recall_fts5_conformal.py` |
| **Longitudinal Watch (`v3.2`–`v3.4`)** *(10 migrations across 7 families)* | **9/10** `healthy`, **1/10** `rollback_candidate` (prior `v3.2` `layer3-fastscan` warm idle speedup `1.92x < 2.0x`) | Bootstrap 95% CI `[1.78, 2.24]`; exact sign test `p = 0.001953`; gold abstention Wilson 95% CI `[0.7961, 1.0000]` | **Published snapshot & stats verifier** (live host collectors in `collect_v34_snapshot()` depend on private workspace paths excluded from this public repo) | `examples/reproduce_part_v_stats.py` |

---

## Repository Map

```text
autopoiesis/
├── assets/
│   ├── logo-autopoiesis-{light,dark}.svg        # Cybernetic membrane emblem (auto light/dark)
│   ├── social-preview-1280x640.{svg,png}        # Open Graph social card (1280x640)
│   ├── architecture-v34.svg                     # Vector 4-plane cybernetic diagram
│   └── demo-v34-terminal.svg                    # Animated vector terminal demo (generated from live CLI runs)
├── ARCHITECTURE.md                              # Cybernetic foundations (Ashby, Maturana/Varela, von Foerster, Thompson, Di Paolo) & RAPL math
├── docs/INTEGRATION_PROMPT.md                   # Copy-paste agent integration prompt (EN + collapsible ES) & 3-level adoption guide
├── CHANGELOG.md · CITATION.cff · CODE_OF_CONDUCT.md · SECURITY.md · CONTRIBUTING.md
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
│   ├── init_workspace.py                        # Zero-dependency 3-level workspace bootstrap (dry-run default + --apply + --verify)
│   ├── render_terminal_demo_svg.py              # Reproducible animated SVG terminal generator (--check drift guard)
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
    └── test_layer3_rust_parity.py · test_telemetry_duckdb_and_hooks.py · test_init_workspace.py · test_render_terminal_demo_svg.py
```

---

## Full Verification Suite (Python + Rust + Privacy Gate)

```bash
# 1. Fail-closed secret & private-IP sweep across all text, SVG, and config assets
python3 scripts/scan_secret_literals.py --include-private-ips README.md ARCHITECTURE.md CHANGELOG.md CITATION.cff CODE_OF_CONDUCT.md SECURITY.md CONTRIBUTING.md .github docs assets/logo-autopoiesis-light.svg assets/logo-autopoiesis-dark.svg assets/social-preview-1280x640.svg assets/architecture-v34.svg assets/demo-v34-terminal.svg evals memory playbooks router scripts shared-references skills specs tools/layer3-fastscan/src tools/layer3-fastscan/Cargo.lock
python3 scripts/scan_secret_literals.py examples tests

# 2. Shell syntax verification (individually per script, failing on any error)
for s in scripts/agent/agy-bridge scripts/codex_mcp.sh scripts/rotate_memory_logs.sh scripts/apply_github_repo_metadata.sh; do
  bash -n "$s" || exit 1
done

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

This repository is exported exclusively through a staging, allowlist-driven, fail-closed privacy gate (`0` secrets, `0` personal paths, `0` internal hostnames, `0` private transcripts across all scannable text/SVG/lock files; binary raster previews like `assets/social-preview-1280x640.png` are generated directly from scanned SVG sources). Host-coupled local wiring (Qdrant/Ollama daemon units, desktop notifications, private handoffs, and provider credential files) intentionally remains outside this companion.

- Selected Layer 3 verbatim recall patterns (`elide_data_uris`, balanced block quotas, offset drill-down, zero-LLM SimHash sketches) were adapted in Python/Rust from [huggingface/funes](https://github.com/huggingface/funes) (Apache-2.0).
- Comparative study of `7` open-source agent-memory & task-graph repositories informed this release: `huggingface/funes`, `beads`, `Zero-mem`, `HippoRAG`, `LongMemEval`, `A-MEM`, and `langmem`.
- Primary theoretical & statistical references (22-work synthesis, see [ARCHITECTURE.md](ARCHITECTURE.md) and [CITATION.cff](CITATION.cff)): Borges (1944), Ashby (1956), Maturana & Varela (1980), Brooks (1986), von Foerster (2003), Di Paolo (2005), Thompson (2007), Shafer & Vovk (2007), Fernández/Maldonado/Gershenson (2014), Varela/Thompson/Rosch (2017), Angelopoulos & Bates (2023), Chen et al. / FrugalGPT (2023), Froese & Ikegami (2023), Packer et al. / MemGPT (2023), Miller (2024), Wu et al. / LongMemEval (2024), Chhikara et al. / Mem0 (2025), Rasmussen et al. / Zep (2025), Tomczyk (2025), Xu et al. / A-MEM (2025), Zönnchen & Socher (2025), Yolles (2026), and Zhang et al. / A-MAC (2026).

> **v3.1 corollary:** the system is allowed to fail and fall back; it is not allowed to do so silently.  
> **v3.2 corollary:** a system evolves for real only when its confidence intervals and rollback gates are allowed to prove your own migrations wrong.  
> **v3.4 corollary:** an agent memory becomes trustworthy when forgetting, contradicting, and abstaining are deterministic, auditable, and cheaper than guessing.
