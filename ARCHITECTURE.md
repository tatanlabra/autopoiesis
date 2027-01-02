# Architecture — `Autopoiesis v3.4` *(formerly `penta-agent`)*

This document explains how **Autopoiesis v3.4** works—starting from the practical engineering intuition in plain language, then mapping each mechanism to its cybernetic roots (a 22-work, 7-repository synthesis) and exact mathematical bounds.

---

## 0. The Mental Model in 60 Seconds (From Everyday Problem to Design)

If you strip away the academic vocabulary, five everyday analogies explain the entire architecture:

1. **Circuit breakers before intelligence (*Brooks guards*):** you do not ask a language model whether a file contains an API key or whether a task list still has unfinished work. Fast deterministic scripts (`0` tokens, `< 150 ms`) trip first—like a smoke detector—before an expensive or irreversible mistake lands.
2. **A bank ledger that never erases history (*bi-temporal memory*):** when a rule changes in December, overwriting October's record destroys auditability. Storing both *valid time* (`t_valid`: when a rule applied in the world) and *transaction time* (`t_tx`: when we learned or corrected it) lets you answer both *"what is true today?"* and *"what did we believe back in November?"* without ever running `DELETE`.
3. **A cockpit checklist, not a 500-page binder (*bounded `<= 2,048 B` active card*):** dumping entire logs into every prompt causes Jorge Luis Borges's *Funes* problem—total recall that ruins judgment. A strict 2 KB startup card holds only active invariants and *failed dead ends* (`[-]`) so agents stop repeating solved failures.
4. **Permission to say "I don't know" (*Split-Conformal abstention*):** ordinary similarity search always returns a "top hit" even when the answer is missing from memory. Split-Conformal prediction gives a finite-sample rule for refusing weak matches—and its own math tells us honestly when our test set is still too small (`n = 15` negatives is insufficient; at least `39` are needed for a 5% guarantee).
5. **Checking the electricity bill (*second-order watch + RAPL*):** a microbenchmark can make almost any Rust rewrite look exciting if you compare it against unoptimized Python. Measuring full-system wall time, maintenance cost, and actual CPU energy (via Linux RAPL counters) kept us from promoting 4 unnecessary Rust rewrites—and automatically flagged our own earlier `v3.2` Rust scanner (`1.92x < 2.0x`) for review when its edge shrank (subsequently retained in `v3.5.1` via a disclosed post-hoc joint rule: `>= 1.5x` and `delta_median_ci95_ms[0] >= 1,000 ms` with exact parity; see `CHANGELOG.md`).

The sections below formalize each of these five ideas with their theoretical sources, exact formulas, and verifiable scripts.

---

## 1. Human-Governed Verification Loop & Borrowed Closure (No Anthropomorphic Autopoiesis)

Informed by second-order cybernetics and enactive cognitive science — read directly in the local 22-work corpus (Ashby 1956; von Foerster 2003; Thompson 2007; Varela, Thompson & Rosch 2017; Tomczyk 2025; Yolles 2026) alongside secondary/literature citations (Maturana & Varela 1980; Brooks 1986; Di Paolo 2005) — an isolated LLM is **heteropoietic** (produced and bounded from the outside): it exhibits what Yolles (2026) interprets as *borrowed closure* (borrowing topology from its prompt and context window) and generates statistically plausible continuations rather than biological autopoiesis or Luhmannian *re-entry*.

In **Autopoiesis**, *operational closure* is used strictly as an **engineering analogy** for a **human-governed verification loop** across the coupled human-artifact system (not full autonomous closure, since promotion, rollback decisions, and shadow integration remain governed by human review):

```text
{ Human Authority + Non-Suppressible Guards + Agent Trident (Claude / Codex / Gemini) + Versioned Repository }
```

Every LLM output is treated as an unverified **candidate** (*Cybernetic Archivist* stance) until checked by an external oracle (tests, static checks, git state, hardware counters) or an independent peer reviewer.

### Iconographic & Formal Mapping

| Everyday Question | Theoretical Principle | Primary Source | Engineering Mechanism in `Autopoiesis v3.4` |
|---|---|---|---|
| *What gets into long-term memory?* | **Operational closure & semipermeable boundary** | Maturana & Varela (1980); Thompson (2007) | Selective admission membrane (Class-R policy + 0-LLM A-MAC gate) protecting canonical memory |
| *How do we block bad moves cheaply?* | **Law of Requisite Variety (`V(O) ≥ V(D) − V(R)`)** | Ashby (1956, `S.11/7`, `S.12/3–5`) | Cause-controlled pre-execution hooks (`D → R → T`) for hard risks + error-controlled closeout veto for reversible steps |
| *How do we spot slow drift before failure?* | **Adaptivity near viability boundary (`∂η`)** | Ashby (1956, `S.10/3`); Di Paolo (2005) in Thompson (2007, Cap. 6) | 10-migration 95% CI watch detecting drift toward the boundary `∂η` of Ashby's acceptable state set `η` (`rollback_candidate`) before collapse |
| *What deserves promotion vs forgetting?* | **Eigenbehaviors (`x* = f(x*)`) & *Memory without Record*** | von Foerster (2003, Caps. 1, 3, 11) | Rejecting Borges's *Funes* "dead storage"; heuristic classifier (`eigen_promoted` vs `staging_only` requiring multi-session recurrence or a falsified gate + discard condition; `build_retentive_block()` renders active rows and preserves falsified `[-]` branches) |
| *How do past, present, and future work together?* | **Active Context Card (Recollection / Retention) · Reminiscence · Protention** | Husserl / Varela in Thompson (2007, Cap. 11) | `<= 2 KB` active card (recollection when queried on demand; retention only when auto-injected at session start) preserving active + falsified (`[-]`) branches; on-demand FTS5/Layer 3 recall; `ROJO → VERDE` contracts |

---

## 2. Four-Plane Cumulative Architecture (Non-Suppressible Guards + Anti-Funes Core)

### Plane 1 · Non-Suppressible Guards (`0` tokens, `< 150 ms`)
Uses cumulative layers with guards that cannot be suppressed by agent prompts or context (explicit operator environment overrides such as `PENTA_CLOSEOUT_GUARD=off` remain available only for human emergency rollback), taking Rodney Brooks's subsumption architecture (cited in Varela, Thompson & Rosch 2017) as **inspiration**: each lower level runs standalone without depending on upper layers, while upper layers call Level 1 guards directly as hard dependencies rather than autonomous concurrent activities:
- `scripts/redaction_primitives.py` + `scripts/scan_secret_literals.py`: shared token-pattern table (`ghp_/gho_/github_pat_`, `AKIA/ASIA`, JWT, DB URLs with credentials, private keys, private IPs), fail-closed on unreadable/missing paths (`exit 2`), UTF-16/latin-1 decoding.
- `scripts/closeout_tree_guard.py`: validates DAG acyclicity, structured `verification.ref` grammar (`cmd:...#exit`, `test:...#res`, `gate:...`, `file:...@sha256`), terminal dependency invariants (`verified_green` cannot depend on `deferred_governed`/`open`), git cleanliness (`--strict-git`), and exports `.d2` / `.svg` closure trees in `< 1 ms`.

### Plane 2 · Anti-Funes Bi-Temporal Core *(verified shadow track)* (`scripts/anti_funes_shadow.py`)
Naive memory accumulates stale facts (*Funes el memorioso*, Borges 1944). LLM-heavy memory extractors pay 1–3 slow model calls per turn. `Autopoiesis` separates:
- **0-LLM 4-signal A-MAC-inspired admission gate** (Zhang et al. 2026): type prior (strict enum), lexical novelty (any high-overlap candidate whose normalized text differs from an active record returns `conflict_requires_supersedes` rather than silently discarding it as duplicate), provenance grounding (note: without `source_excerpt`, signal `C` validates `source_ref` syntax rather than semantic corroboration), and recency. Zhang et al. (2026, Table 4) report that the LLM Utility signal accounts for `97.6%` of total A-MAC latency (`2,580` of `2,644 ms`) while achieving `31%` overall latency reduction vs. A-MEM; our deterministic 0-LLM approximation eliminates LLM calls on the write path (`anti_funes_shadow.py shadow-diff`: `~0.65 ms` p95 on `49` live events and `14.98 ms` p95 on `5,326` historical events across rotated `.gz` logs; historical `shadow-diff` shows `0` eigen promotions because legacy logs rarely record `session_id`).
- **Append-only bi-temporal SQLite**: every fact carries canonical UTC (`Z`) valid time (`t_valid`, `t_invalid`) and transaction time (`t_created`, `t_expired`) with monotonically increasing `version_seq`. Contradictions (`supersedes_id`, validated to exist) expire the prior transaction row (`t_expired = t_created`) and append a new row carrying `t_invalid = t_valid` so historical `(as_of, as_of_tx)` queries remain intact without physical `DELETE`; default queries anchor `as_of = now` (UTC) so future-dated rules never displace today's active fact; re-ingesting an already-superseded `(memory_id, content_hash)` is idempotent and never revives it.
- **Bounded active context card (`<= 2,048 B` UTF-8)**: reserves byte quotas for `Invariants [!]` and `Falsified Branches [-]` so recent decisions never starve critical constraints, neutralizes Markdown/newline injection on write and render, prioritizes `eigen_promoted` lessons (accumulated across distinct sessions), and prints an explicit omission notice when active items overflow.

### Plane 3 · Exact Local Recall, Split-Conformal Abstention *(exploratory, gated OFF)* & Layer 3 Rust (`scripts/recall_fts5_conformal.py`, `scripts/session_recall_layer3.py`, `tools/layer3-fastscan/`)
- On a real developer memory corpus (`794` documents, `2,310` chunks × `1,024` dims = `9.02 MB` float32), exact NumPy cosine similarity runs in `0.79 ms` median (10.1× faster than local HTTP vector RPC) and SQLite FTS5 BM25 runs in `2.05 ms` (`9.66 ms` full local engine).
- **Ranking and abstention are strictly decoupled:** query-normalized ratios collapse negative queries (a bad match still gets ratio `1.0`). Abstention uses finite-sample **Split-Conformal Prediction** (secondary literature: Shafer & Vovk 2007; Angelopoulos & Bates 2023) with Bonferroni split across `m = 2` branches (`alpha_branch = alpha / 2`):
  - For `n` calibration negatives, order statistic `k = ceil((n + 1) * (1 - alpha_branch))`.
  - When `alpha = 0.05` (`alpha_branch = 0.025`), `n = 15` gives `k = 16 > 15` → threshold `+inf` (honest fail-closed refusal). The exact finite minimum for calibration alone is **`n >= 39`** (`ceil(40 * 0.975) = 39`), plus a strictly **separate** blind test set (`>= 59` negatives to prove false-positive rate `<= 5%` at 95% confidence with 0 errors), under exchangeability of real queries.
- **Layer 3 verbatim recall** provides on-demand transcript forensics with inline data-URI elision, balanced block quotas, zero-LLM SimHash sketches, and an optional zero-dependency Rust scanner (`tools/layer3-fastscan`) with 1-flag fallback (`PENTA_LAYER3_RUST_BIN=off`).

### Plane 4 · Second-Order Empirical Observation (`scripts/autopoiesis_longitudinal.py`, `scripts/model_self_diagnosis.py`, `scripts/query_telemetry.py`)
- **In-memory DuckDB telemetry** (`enable_external_access=false`, `lock_configuration=true`, single `SELECT`) over canonical append-only JSONL + monthly `.gz` rotations.
- **Model & effort self-diagnosis** (`model_self_diagnosis.py`): Wilson 95% CIs per arm, Miller (2024) cluster-adjusted paired SE for `A - B` comparisons, FrugalGPT equivalence margins, and explicit `INSUFFICIENT_SAMPLE` abstention.
- **Two-Level Python vs. Rust & Hardware RAPL Decision Rule:**
  - *Level 1 (same language / architecture):* promote if conservative 95% CI bound `> 0`, payback `<= 12 mo`, and saves `>= 5 min/mo` interactive wait, `>= 30 CPU-min/mo`, `>= 5 Wh/mo`, or `>= 100 MB` RAM.
  - *Level 2 (add compiled Rust):* benchmark strictly against *optimized Python* (never naive Python), requiring `>= 15 min/mo` interactive wait, `>= 60 CPU-min/mo`, or `>= 10 Wh/mo` net CPU-package energy with conservative p95 payback `<= 6 mo` including bilingual maintenance.
  - Outcome across 13 real components: `~195 Wh/mo` and `15.5 CPU-h/mo` captured in Level 1; `0/4` Rust candidates cleared Level 2 (empirical crossover pinpointed at `+10.89 Wh/mo [8.24, 13.68]` at `21,600 runs/mo`).
- **Longitudinal Watch (`specs/migrations-watch.json`):** tracks `10` migrations across `7` families and automatically flags `rollback_candidate` whenever a threshold fails (e.g., `capa3_rust_fastscan` failed the prior Part V `>= 2.0x` rule at `1.92x`, preserved in `prior_rule_part_v`, before the disclosed post-hoc `v3.5.1` joint rule requiring `>= 1.5x` and `delta_median_ci95_ms[0] >= 1,000 ms` with exact parity).
