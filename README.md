<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo-autopoiesis-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/logo-autopoiesis-light.svg">
  <img alt="Autopoiesis — Operational Closure, Bi-Temporal Memory, and Falsifiable Verification for Multi-Agent Systems" src="assets/logo-autopoiesis-light.svg" width="720">
</picture>

**Operational Closure, Bi-Temporal Memory, and Falsifiable Verification for Multi-Agent Systems**

*Formerly `penta-agent` · Coupled `{Human Authority + Brooks Guards + Agent Trident (Claude · Codex · Gemini) + Repo}`*

[![Release](https://img.shields.io/badge/release-v3.5.1-0ea5e9?style=flat-square)](https://github.com/tatanlabra/autopoiesis/releases/tag/v3.5.1)
[![Python](https://img.shields.io/badge/python-3.11%2B%20stdlib%20core-3776ab?style=flat-square)](#30-second-reproducible-quickstart)
[![Rust](https://img.shields.io/badge/rust-2021%20(v3.2%20optional%2C%200%20deps)-ea580c?style=flat-square)](tools/layer3-fastscan)
[![License](https://img.shields.io/badge/license-MIT-10b981?style=flat-square)](LICENSE)
[![Methodology](https://img.shields.io/badge/verification-95%25%20CI%20%2B%20RAPL%20%2B%20Falsified%20Gates-6366f1?style=flat-square)](ARCHITECTURE.md)

<br/>

<img src="assets/autopoiesis.webp" alt="Autopoiesis — self-maintaining cell inspecting itself and renewing its membrane with golden vesicles" width="100%"/>

</div>

---

Sanitized, runnable public companion (`github.com/tatanlabra/autopoiesis`, formerly `tatanlabra/penta-agent`) for the engineering series on [**3cucharadas.cl**](https://3cucharadas.cl) (*Multi-agent work in three spoonfuls, Parts I–V*, and its empirical closure on **Rust, hardware energy, the scientific method, and agent memory built to forget**).

> **In short — what this repository gives you (and where the three parts go):**
> If you use coding agents (Claude Code, Codex, Gemini/Antigravity, or Cursor) every day, you have probably seen them leak a path or token, repeat a mistake you already fixed last week, or claim a rewrite is "faster" without proof. **Autopoiesis v3.4** replaces guesswork with three concrete, local-first building blocks that run on Python 3.11+ standard library with zero API keys:
> 1. **Fast safety guards (`0` tokens):** catch secrets and unfinished tasks in milliseconds before they land in Git.
> 2. **Memory built to forget (`<= 2,048 B` active card):** remembers current rules *and* failed dead ends without paying an LLM on every turn.
> 3. **Honest measurement (95% confidence intervals + energy):** tests whether a model switch or Rust rewrite actually pays off—and flags our own past optimizations when they regress.

> **Current status and honest limits (`v3.5.1`, 2027-01-01):**
> - **Memory has not been shown to improve real work sessions.** An exploratory retrieval screen was invalidated by instrumentation and blinding defects; no causal task-performance gain from agent memory is claimed.
> - **Anti-Funes runs in shadow mode only** (it does not intervene in live coding sessions). In `v3.5.1`, if `scan_secret_literals` or `redaction_primitives` cannot load (transient or permanent failure), shadow writes reject fail-closed (`secret_scanner_unavailable` / `secret_redactor_unavailable`) instead of falling back to a reduced regex set (no leak was observed).
> - **Optional Rust Layer 3 scanner (`tools/layer3-fastscan`) — disclosed post-hoc rule change:** Rust **failed** the prior Part V `>= 2.0x` rollback threshold (`1.92x` in Part V; `1.69x`, `1.67x`, `1.70x` in three post-reboot idle runs on 2027-01-01). **After observing those results**, the maintainer decided to retain Rust under a revised joint rule requiring exact parity, `median_speedup >= 1.5x`, **and** `delta_median_ci95_ms[0] >= 1,000 ms` (the three post-reboot runs achieved lower 95% CI savings of `1,483–1,521 ms`). The historical `1.92x` Part V run lacked `delta_median_ci95_ms` and is **not** presented as passing the new rule (it remains evaluated under `prior_rule_part_v`).
> - **Longitudinal watch today (`10` tracked migrations):** under mandatory evidence rules (correcting the earlier v3.4 «9/10 `healthy`» count where S14 and CSI lacked recorded evidence — see [`CHANGELOG.md`](CHANGELOG.md)), the 2026-12-30 baseline was **7 healthy, 1 alert (`rollback_candidate`: Rust `1.92x < 2.0x`), 2 unmeasured (`review_due`: S14 & CSI)**; on 2027-01-01 under `v3.5.0` (after live S14 and CSI measurements, before changing the Rust rule) it was **9 healthy, 1 alert (`rollback_candidate`: Rust `1.92x < 2.0x`), 0 unmeasured**; under `v3.5.1`'s disclosed post-hoc Rust rule over the three post-reboot runs it stands at **10 healthy, 0 alert, 0 unmeasured**.

---

## Why Most Agent Memory and Self-Improvement Setups Break Down

Before looking at code or theory, it helps to name the three everyday failure modes this project was built to solve:

1. **Self-congratulatory "self-improvement":** an agent tweaks its own prompts or tools and declares victory without paired tests, confidence intervals, or a rule for rolling back bad changes.
2. **The *Funes* memory problem (hoarding everything):** inspired by Jorge Luis Borges's character who could remember every leaf on every tree yet could not think, naive agent memory dumps every past log and outdated rule into context until contradictions drown out the truth. The usual alternative—calling an LLM 1 to 3 times on every single turn just to summarize memory—is slow and expensive.
3. **Hype-driven rewrites:** rewriting Python scripts in Rust based on an isolated microbenchmark against sloppy Python, without checking whether the script actually sits on the critical path, saves real CPU energy (in watt-hours per month), or justifies maintaining two languages.

### How `Autopoiesis v3.4` Approaches Each One

Instead of trusting what a model *says* it did, **`Autopoiesis v3.4`** treats every memory rule, model preference, and Rust migration as a **falsifiable scientific hypothesis**—something a deterministic test must be able to prove wrong:

<p align="center">
  <img src="assets/architecture-v34.svg" alt="Autopoiesis v3.4 Operational Closure, Bi-Temporal Memory, and Falsifiable Verification Architecture" width="100%"/>
</p>

- **Cumulative layers with non-suppressible guards (`0` tokens, `< 150 ms`):** inspired by Rodney Brooks's *subsumption* architecture (used as inspiration for self-contained layers where lower layers do not depend on upper ones, though upper layers invoke lower guards directly as dependencies), fast local scripts scrub secrets (`scan_secret_literals.py`) and block unfinished or unverified work trees (`closeout_tree_guard.py`) before irreversible mistakes happen.
- **Anti-Funes bi-temporal memory *(verified shadow track)*:** combines a fast, zero-LLM admission filter (inspired by A-MAC; scores type, novelty, traceability, and recency — measured via `anti_funes_shadow.py shadow-diff`: `~0.65 ms` p95 on `49` live events and `14.98 ms` p95 on `5,326` historical events across rotated `.gz` logs; without `source_excerpt`, signal `C` validates `source_ref` syntax rather than semantic corroboration) with an append-only **bi-temporal** SQLite store—meaning every fact records both *when it was true in the real world* (`t_valid`/`t_invalid`) and *when the system learned or corrected it* (`t_created`/`t_expired`). At startup, the agent gets a compact active memory card capped at **2,048 bytes** (like a cockpit checklist) with reserved quotas for invariants and failed dead ends (`[-]`), plus an explicit omission notice when active items overflow. Note: multi-session `eigen_promoted` recurrence works in shadow SQLite when distinct `session_id`s are supplied, while historical `shadow-diff` remains at `0` promotions because legacy event logs rarely carry `session_id`.
- **Local hybrid search + calibrated refusal *(exploratory module, gated OFF by default)*:** pairs exact NumPy vector similarity (0.79 ms over 9.02 MB of embeddings) with SQLite FTS5 keyword search (2.05 ms) and **Split-Conformal abstention** (a statistical guarantee that tells the retriever *"say 'I don't know' instead of guessing"*). Because the math proves 15 negative test examples are too few for a 5% error guarantee (the finite minimum is 39 for calibration alone, plus `>= 59` separate blind test negatives to bound false positives `<= 5%`), this module stays honestly switched OFF until separate calibration and blind test sets are collected.
- **Empirical watchdogs that can prove us wrong:** using 95% confidence intervals and Linux **RAPL** (*Running Average Power Limit*, hardware counters that measure actual CPU and RAM energy in joules), the watch automatically raises `rollback_candidate` (for human review, never silent self-mutation) whenever a past optimization stops earning its keep—including our own earlier `v3.2` Rust session scanner (`tools/layer3-fastscan`) when warm-cache speedup fell to `1.92x` against the prior `2.0x` threshold (subsequently retained in `v3.5.1` under a disclosed post-hoc `>= 1.5x` + `>= 1,000 ms` 95% CI rule — see [`CHANGELOG.md`](CHANGELOG.md)).

Think of the memory stack in three practical layers (echoing Husserl and Evan Thompson's temporal structure): **Layer 1 / Active Context Card** (the tiny `<= 2 KB` startup checklist—*recollection* when queried on demand, *retention* only when auto-injected at session start), **Layer 2 / Reminiscence** (searchable hybrid notes when you need history), and **Layer 3 / Verbatim Forensics** (exact session transcripts with fail-closed redaction and optional Rust acceleration), all held accountable by **Protention** (falsifiable `RED → GREEN` contracts).

> **A note on scientific honesty (why call it *Autopoiesis* — and what it does *not* claim):** Informed by a 22-work synthesis corpus (read directly: Ashby 1956; von Foerster 2003; Thompson 2007; Varela, Thompson & Rosch 2017; Yolles 2026; Zhang et al. 2026; among others) plus secondary/literature references (Maturana & Varela 1980; Brooks 1986; Di Paolo 2005; Shafer & Vovk 2007; Angelopoulos & Bates 2023), an isolated LLM is **not** biologically autopoietic—it is *heteropoietic*, borrowing structure from its prompt and context (*borrowed closure*, Yolles 2026). Here, *operational closure* is used strictly as an **engineering analogy** for a **human-governed verification loop** across the coupled system **`{Human Authority + Non-Suppressible Guards + Agent Trident + Versioned Repository}`**, where every model output remains an unverified candidate until an external check clears it.

### Where to Start (Depending on Your Goal)

| If you want to… | Start here | Time |
|---|---|---:|
| **See it work live** with zero setup or API keys | Run `python3 examples/demo_v34_autopoiesis_memory.py` below | 30 s |
| **Adopt it in your own repo** with Claude Code, Codex, Antigravity, or Cursor | Read [`docs/INTEGRATION_PROMPT.md`](docs/INTEGRATION_PROMPT.md) and run `scripts/init_workspace.py` | 5 min |
| **Understand the cybernetic ideas & math** in plain language | Read [`ARCHITECTURE.md`](ARCHITECTURE.md) | 5 min |
| **Audit every benchmark number** or contribute a PR | Run the [Full Verification Suite](#full-verification-suite-python--rust--privacy-gate) and see [`CONTRIBUTING.md`](CONTRIBUTING.md) | 3 min |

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
| **Write-path LLM token cost** | `0` tokens | `0` tokens | LLM call(s) per turn | LLM entity/edge extraction | LLM self-editing tool calls | LLM note/link synthesis | **`0` tokens** (A-MAC-inspired 4-signal gate via `anti_funes_shadow.py shadow-diff`: `~0.65 ms` p95 on `49` live events / `14.98 ms` p95 on `5,326` historical events) |
| **Bi-temporal contradictions & retroactive fixes** | None (old & new collide) | Verbatim log only | Overwrite / update | **Bi-temporal KG** (`t_valid` + `t_tx`, requires graph DB) | Agent self-editing tool calls (in-place) | Link evolution | **Append-only bi-temporal SQLite *(shadow track)*** (`t_valid`/`t_invalid` + `t_created`/`t_expired`, `0` servers) |
| **Hard startup context bound** | Unbounded | Pull on demand | Top-k variable | Subgraph variable | **Bounded core blocks** | Top-k variable | **Hard `<= 2,048 B` UTF-8 active memory card** (`anti_funes_shadow.py` reserves quotas for invariants & falsified `[-]` branches, emits omission notices, and exports `<= 1.5 KB` handoff cards with SHA-256) |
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
| **LongMemEval-Penta v1** *(48 cases, 8 clusters: temporal updates `KU`, abstentions `ABS`, multi-session recall `MR`; 1–2 facts per case)* | **95.83%** per-case isolated store (`KU = 100%`, `ABS = 100%`, `MR = 87.5%`). **Honest ablation baselines:** simple lexical threshold (`0.24`, no heuristics) = **79.2%** (`ABS 50%`, `KU 100%`, `MR 87.5%`); all 65 facts in a single unified store = **89.6%** (`ABS 81.3%`, `KU 100%`, `MR 87.5%`); naive Funes without abstention = **39.58%** (`ABS 0%`, `KU 18.8%`, `MR 100%`) | Construction caveats: in `16/16` `KU` cases only 1 active fact exists (`t_invalid IS NULL`), and naive baseline ran with abstention OFF; `evaluate_longmemeval_penta.py` does not measure gate latency (`anti_funes_shadow.py shadow-diff` measures `~0.65 ms` p95 on `49` live events and `14.98 ms` p95 on `5,326` historical events) | **Diagnostic shadow benchmark (not a blind generalization proof):** lists in `anti_funes_shadow.py` overlap `ABS` cases; blind holdout evaluation scheduled for next wave | `scripts/evaluate_longmemeval_penta.py` |
| **Two-Level Python vs. Rust & Hardware RAPL Audit** *(13 local components)* | **0/4** new `v3.4` Rust prototypes promoted over optimized Python (archived; separate from prior `v3.2` `layer3-fastscan`); **8** Level-1 Python/PyArrow/DuckDB/arch fixes saved **`~195 Wh/mo`** & **`15.5 CPU-h/mo`** | Randomized complete blocks, 4,000-draw block bootstrap 95% CI, Holm-Bonferroni (`m=8` confirmatory contrasts; all promoted Level-1 `p_adj < 0.05`). Exact Rust crossover: **`+10.89 Wh/mo [8.24, 13.68]`** at `21,600 runs/mo` | **Published dataset & decision-rule consistency check** (live RAPL energy counters & bootstrap require the original host; confirmatory Level 1 deployed locally) | `examples/reproduce_v34_rust_and_memory_benchmarks.py` |
| **Contextual Memory Autopsy & Split-Conformal Calibration** *(794 docs, 2,310 × 1,024 vectors = 9.02 MB)* | Exact NumPy **`0.79 ms`** vs HTTP vector DB `7.9 ms` (`10.1x`); SQLite FTS5 **`2.05 ms`**; full local engine **`9.66 ms`**; leave-one-out cross-validation (**LOOCV**) **`63.3% → 83.3%`** (`+20.0 pp`); `0/2` abstention on near-domain hard negatives | Permutation `p = 0.031` (dev); canonical paraphrases `-7.8 pp` (`p = 0.25`). Exact conformal math proves `n = 15` negatives yields `+inf` (minimum `n >= 39` under exchangeability; target blind holdout `130 pos + 52 neg`) | **Conformal math live re-executed; retrieval metrics exploratory — gated OFF** until independent blind holdout | `scripts/recall_fts5_conformal.py` |
| **Longitudinal Watch (`v3.2`–`v3.5.1`)** *(10 migrations across 7 families)* | **2027-01-01 `v3.5.1`:** **10** `healthy`, **0** alert, **0** unmeasured under the disclosed post-hoc Rust rule (`1.67x–1.70x >= 1.5x` and lower 95% CI `1,483–1,521 ms >= 1,000 ms`). Under the prior Part V `>= 2.0x` rule (`v3.5.0`), Rust remained in alert (`9 healthy, 1 rollback_candidate, 0 unmeasured`; historical 2026-12-30 baseline was **7** `healthy`, **1** alert `1.92x < 2.0x`, **2** unmeasured `review_due` for S14 & CSI) | Part V historical (`prior_rule_part_v`): bootstrap 95% CI `[1.78, 2.24]`, exact sign test `p = 0.001953`. Post-reboot 3x idle (`v3.5.1`): speedups `1.69x / 1.67x / 1.70x`, delta 95% CI lows `1,483 / 1,491 / 1,521 ms`. Gold abstention Wilson 95% CI `[0.7961, 1.0000]`; S14 dual-detector scan `0/15` leaks; CSI ATIF `3/3` pass | **Live evidence-backed watch (`v3.5.1`) + published Part V stats verifier** (private workspace collectors excluded from public clone; demo uses synthetic fixture; historical `1.92x` is not evaluated as passing the new rule) | `examples/reproduce_part_v_stats.py` |

---

## Repository Map

```text
autopoiesis/
├── assets/
│   ├── autopoiesis.webp                         # 2.4:1 silent animated hero (1200x500, 5.5 s loop, optical-flow seam + vesicle relay)
│   ├── autopoiesis-isometric.webp               # 30-degree isometric cell closing visual (1120x747)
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

This repository is exported exclusively through a staging, allowlist-driven, fail-closed privacy gate (`0` secrets, `0` personal paths, `0` internal hostnames, `0` private transcripts across all scannable text/SVG/lock files; binary raster previews like `assets/social-preview-1280x640.png` are generated directly from scanned SVG sources, and `assets/autopoiesis.webp` / `assets/autopoiesis-isometric.webp` are sanitized visual assets composed offline without private data). Host-coupled local wiring (Qdrant/Ollama daemon units, desktop notifications, private handoffs, and provider credential files) intentionally remains outside this companion.

- Selected Layer 3 verbatim recall patterns (`elide_data_uris`, balanced block quotas, offset drill-down, zero-LLM SimHash sketches) were adapted in Python/Rust from [huggingface/funes](https://github.com/huggingface/funes) (Apache-2.0).
- Comparative study of `7` open-source agent-memory & task-graph repositories informed this release: `huggingface/funes`, `beads`, `Zero-mem`, `HippoRAG`, `LongMemEval`, `A-MEM`, and `langmem`.
- Theoretical & statistical references (see [ARCHITECTURE.md](ARCHITECTURE.md) and [CITATION.cff](CITATION.cff)):
  - *Read directly in the local 22-work synthesis corpus:* Borges (1944), Ashby (1956), von Foerster (2003), Thompson (2007), Fernández/Maldonado/Gershenson (2014), Varela/Thompson/Rosch (2017), Chen et al. / FrugalGPT (2023), Froese & Ikegami (2023), Packer et al. / MemGPT (2023), Miller (2024), Wu et al. / LongMemEval (2024), Chhikara et al. / Mem0 (2025), Rasmussen et al. / Zep (2025), Tomczyk (2025), Xu et al. / A-MEM (2025), Zönnchen & Socher (2025), Yolles (2026), and Zhang et al. / A-MAC (2026).
  - *Cited via secondary works / external literature (not inside the local 22-work corpus):* Maturana & Varela (1980), Brooks (1986), Di Paolo (2005), Shafer & Vovk (2007), and Angelopoulos & Bates (2023).

<p align="center">
  <img src="assets/autopoiesis-isometric.webp" alt="Autopoiesis — 30-degree isometric cell maintaining its membrane with wrench, thermometer, and budding golden vesicle" width="560"/>
</p>

> **v3.1 corollary:** the system is allowed to fail and fall back; it is not allowed to do so silently.  
> **v3.2 corollary:** a system evolves for real only when its confidence intervals and rollback gates are allowed to prove your own migrations wrong.  
> **v3.4 corollary:** an agent memory becomes trustworthy when forgetting, contradicting, and abstaining are deterministic, auditable, and cheaper than guessing.
