# Architecture — `Autopoiesis v3.4` *(formerly `penta-agent`)*

This document summarizes the cybernetic principles (grounded in a 22-work, 7-repository synthesis), mathematical bounds, and empirical decision rules behind **Autopoiesis v3.4** (`Operational Closure, Bi-Temporal Memory, and Falsifiable Verification for Multi-Agent Systems`).

---

## 1. Coupled Operational Closure & Borrowed Closure (No Anthropomorphic Autopoiesis)

Drawing on second-order cybernetics and enactive cognitive science — Ashby (1956), Maturana & Varela (1980), von Foerster (2003), Di Paolo (2005), Thompson (2007), Tomczyk (2025), and Yolles (2026) — an isolated LLM is **heteropoietic**: it exhibits what Yolles (2026) interprets as *borrowed closure* (borrowing topology from its prompt and context window) and generates statistically plausible continuations rather than biological autopoiesis or Luhmannian *re-entry*.

In **Autopoiesis**, *operational closure* is applied strictly as an **engineering analogy** for a closed verification loop across the coupled human-artifact system:

```text
{ Human Authority + Deterministic Brooks Guards + Agent Trident (Claude / Codex / Gemini) + Versioned Repository }
```

Every LLM output is treated as an unverified **candidate** (*Cybernetic Archivist* stance) until checked by an external oracle (tests, static checks, git state, hardware counters) or an independent peer reviewer.

### Iconographic & Formal Mapping

| Theoretical Principle | Primary Source | Engineering Mechanism in `Autopoiesis v3.4` |
|---|---|---|
| **Operational closure & semipermeable boundary** | Maturana & Varela (1980); Thompson (2007) | Selective admission membrane (Class-R policy + 0-LLM A-MAC gate) protecting canonical memory |
| **Law of Requisite Variety (`V(O) ≥ V(D) − V(R)`)** | Ashby (1956, `S.11/7`, `S.12/3–5`) | Cause-controlled pre-execution hooks (`D → R → T`) for hard risks + error-controlled closeout veto for reversible steps |
| **Adaptivity near viability boundary (`∂η`)** | Ashby (1956, `S.10/3`); Di Paolo (2005) in Thompson (2007, Cap. 6) | 10-migration 95% CI watch detecting drift toward the boundary `∂η` of Ashby's acceptable state set `η` (`rollback_candidate`) before collapse |
| **Eigenbehaviors (`x* = f(x*)`) & *Memory without Record*** | von Foerster (2003, Caps. 1, 3, 11) | Rejecting Borges's *Funes* "dead storage"; heuristic classifier (`eigen_promoted` vs `staging_only` requiring multi-session recurrence or a falsified gate + discard condition; `build_retentive_block()` renders active rows and preserves falsified `[-]` branches) |
| **Retention · Reminiscence · Protention** | Husserl / Varela in Thompson (2007, Cap. 11) | `<= 2 KB` active card retaining active + falsified (`[-]`) branches; on-demand FTS5/Layer 3 recall; `ROJO → VERDE` contracts |

---

## 2. Four-Plane Anti-Funes Memory & Verification Stack

### Plane 1 · Subsumption Guards (`0` tokens, `< 150 ms`)
Inspired by Brooks's subsumption architecture (Varela, Thompson & Rosch 2017): viability invariants live in fast local scripts that never call an LLM:
- `scripts/redaction_primitives.py` + `scripts/scan_secret_literals.py`: fail-closed secret and private-IP scrubbing.
- `scripts/closeout_tree_guard.py`: validates DAG acyclicity, terminal states (`verified_green`, `falsified_discarded`, `deferred_governed`), git cleanliness (`--strict-git`), and exports `.d2` / `.svg` closure trees in `< 1 ms`.

### Plane 2 · Anti-Funes Bi-Temporal Core *(verified shadow track)* (`scripts/anti_funes_shadow.py`)
Naive memory accumulates stale facts (*Funes el memorioso*, Borges 1944). LLM-heavy memory extractors pay 1–3 slow model calls per turn. `Autopoiesis v3.4` separates:
- **0-LLM 4-signal A-MAC-inspired admission gate** (Zhang et al. 2026): type prior, lexical novelty, traceability, and recency — `1.83 ms` p95 (97.6% lower latency than LLM utility scoring).
- **Append-only bi-temporal SQLite**: every fact carries both valid time (`t_valid`, `t_invalid`) and transaction time (`t_created`, `t_expired`) with monotonically increasing `version_seq`. Contradictions (`supersedes_id`) expire the prior transaction row (`t_expired = t_created`) and append a new row carrying `t_invalid = t_valid` so historical `(as_of, as_of_tx)` queries remain intact without physical `DELETE`; retroactive corrections append a new transaction version via `correct_fact_tx()`.
- **Bounded active memory card (`<= 2,048 B` UTF-8)**: inspired by Husserl/Varela retention and MemGPT core blocks — retains active decisions, invariants, and *falsified* paths so agents do not reopen dead ends.

### Plane 3 · Exact Local Recall, Split-Conformal Abstention *(exploratory, gated OFF)* & Layer 3 Rust (`scripts/recall_fts5_conformal.py`, `scripts/session_recall_layer3.py`, `tools/layer3-fastscan/`)
- On a real developer memory corpus (`794` documents, `2,310` chunks × `1,024` dims = `9.02 MB` float32), exact NumPy cosine similarity runs in `0.79 ms` median (10.1× faster than local HTTP vector RPC) and SQLite FTS5 BM25 runs in `2.05 ms` (`9.66 ms` full local engine).
- **Ranking and abstention are strictly decoupled:** query-normalized ratios collapse negative queries (a bad match still gets ratio `1.0`). Abstention uses finite-sample **Split-Conformal Prediction** (Shafer & Vovk 2007; Angelopoulos & Bates 2023) with Bonferroni split across `m = 2` branches (`alpha_branch = alpha / 2`):
  - For `n` calibration negatives, order statistic `k = ceil((n + 1) * (1 - alpha_branch))`.
  - When `alpha = 0.05` (`alpha_branch = 0.025`), `n = 15` gives `k = 16 > 15` → threshold `+inf` (honest fail-closed refusal). The exact finite minimum is **`n >= 39`** (`ceil(40 * 0.975) = 39`).
- **Layer 3 verbatim recall** provides on-demand transcript forensics with inline data-URI elision, balanced block quotas, zero-LLM SimHash sketches, and an optional zero-dependency Rust scanner (`tools/layer3-fastscan`) with 1-flag fallback (`PENTA_LAYER3_RUST_BIN=off`).

### Plane 4 · Second-Order Empirical Observation (`scripts/autopoiesis_longitudinal.py`, `scripts/model_self_diagnosis.py`, `scripts/query_telemetry.py`)
- **In-memory DuckDB telemetry** (`enable_external_access=false`, `lock_configuration=true`, single `SELECT`) over canonical append-only JSONL + monthly `.gz` rotations.
- **Model & effort self-diagnosis** (`model_self_diagnosis.py`): Wilson 95% CIs per arm, Miller (2024) cluster-adjusted paired SE for `A - B` comparisons, FrugalGPT equivalence margins, and explicit `INSUFFICIENT_SAMPLE` abstention.
- **Two-Level Python vs. Rust & Hardware RAPL Decision Rule:**
  - *Level 1 (same language / architecture):* promote if conservative 95% CI bound `> 0`, payback `<= 12 mo`, and saves `>= 5 min/mo` interactive wait, `>= 30 CPU-min/mo`, `>= 5 Wh/mo`, or `>= 100 MB` RAM.
  - *Level 2 (add compiled Rust):* benchmark strictly against *optimized Python* (never naive Python), requiring `>= 15 min/mo` interactive wait, `>= 60 CPU-min/mo`, or `>= 10 Wh/mo` net CPU-package energy with conservative p95 payback `<= 6 mo` including bilingual maintenance.
  - Outcome across 13 real components: `~195 Wh/mo` and `15.5 CPU-h/mo` captured in Level 1; `0/4` Rust candidates cleared Level 2 (empirical crossover pinpointed at `+10.89 Wh/mo [8.24, 13.68]` at `21,600 runs/mo`).
- **Longitudinal Watch (`specs/migrations-watch.json`):** tracks `10` migrations across `7` families and automatically flags `rollback_candidate` whenever a threshold fails (e.g., `capa3_rust_fastscan` warm-cache speedup `1.92x < 2.0x`).
