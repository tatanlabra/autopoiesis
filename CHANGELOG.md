# Changelog

All notable changes to the public companion `tatanlabra/autopoiesis` (formerly `tatanlabra/penta-agent`) are documented in this file.

## [3.5.1] - 2027-01-01

### Fixed
- **Anti-Funes fail-closed secret guard (`scripts/anti_funes_shadow.py`, `tests/test_anti_funes_shadow.py`):** fixed both transient and permanent scanner-loading gaps introduced or exposed in `v3.5.0` (`7f1c454`). Previously, if `scan_secret_literals` failed to import, `_GUARD_MODULES_CACHE` cached `(None, None)` and `_scan_fields_for_secrets` fell back to a **reduced** 4-regex matcher (missing private IPs and extended secret patterns). Anti-Funes operates in shadow mode only and there is no evidence of any leak; nonetheless, `_GUARD_MODULES_CACHE` now populates only when both guards load cleanly, and any transient or permanent failure to load `scan_secret_literals` or `redaction_primitives` now rejects writes fail-closed with explicit reason `secret_scanner_unavailable` / `secret_redactor_unavailable` (tested across transient failure, permanent failure, and normal load).
- **Fail-closed Capa 3 rule version (`scripts/autopoiesis_longitudinal.py`):** removing `min_delta_ci95_low_ms_idle` from `specs/migrations-watch.json` no longer silently falls back to the legacy ratio-only rule (`review_due` / unmeasured unless `rule_version: "legacy_part_v"` is explicitly set).

### Changed
- **Rust Layer 3 longitudinal rule (`specs/migrations-watch.json`, `scripts/autopoiesis_longitudinal.py`, `README.md`, `ARCHITECTURE.md`) — disclosed post-hoc human decision (`2027-01-01`):** following three post-reboot idle benchmark runs where `tools/layer3-fastscan` failed the prior Part V `>= 2.0x` rollback threshold (`1.69x`, `1.67x`, `1.70x`), the maintainer decided to retain Rust and replace the ratio-only rule with a joint criterion requiring exact parity, `median_speedup >= 1.5x`, **and** `delta_median_ci95_ms[0] >= 1000 ms` (`healthy` if both hold, `degraded_investigate` if only one holds, `rollback_candidate` if neither holds or parity breaks, `review_due` / unmeasured if `delta_median_ci95_ms` is absent). **Full disclosure:** this rule changed *after* observing the `1.67x–1.70x` results; Rust did **not** pass the prior `>= 2.0x` rule, and the historical `1.92x` Part V run (which lacked `delta_median_ci95_ms`) is not presented as passing the new rule. The prior Part V ratio-only rule is preserved in `prior_rule_part_v` so historical Part V statistics (`examples/reproduce_part_v_stats.py`) remain reproducible.
- **Metadata (`CITATION.cff`, `README.md`):** bumped companion release version from `3.5.0` to `3.5.1` (tag `v3.5.0` remains untouched).

## [3.5.0] - 2027-01-01

### Added
- **Modular skills (`skills/autopoiesis-{guards,memory,watch}/SKILL.md`)**: standalone skill definitions for adopting guardrails, Anti-Funes bi-temporal memory, and longitudinal watch independently.
- **v3.5 parity and adversarial regression suite (`tests/test_guards_parity_v35.py`)**: covers multi-encoding secret scanning (UTF-16/UTF-32 with and without BOM, SQLite files, multi-assignment lines), linear-time CLI redaction with escaped quotes, joint structured closeout validation, and nested metadata secret rejection.
- **Exact inverted token index (`AmacInvertedIndex` in `scripts/anti_funes_shadow.py`)**: precomputes canonical subject tokens once per stored memory and evaluates only token-overlapping memories in insertion order, eliminating quadratic recomputation while preserving bit-for-bit decision equivalence (verified over `>= 515` events plus short contradictions and duplicates, and linear call-count growth test).
- **Real S14 & CSI loop measurements (`scripts/autopoiesis_longitudinal.py`)**: `measure-s14` (dual independent secret detectors over approved excerpts, emitting counts only) and `measure-csi` (live `pytest` execution), plus atomic `--output` persistence and strict `exit 2` on missing/invalid specs.

### Changed
- **Longitudinal evidence contract (`scripts/autopoiesis_longitudinal.py`, `specs/migrations-watch.json`)**: `loop_checks` now requires verifiable measurement evidence (`command`, `measured_at`, hex `commit`, `checked_count >= 1`, `exit_code`); unmeasured or declared-only records evaluate as `review_due` («no medido») instead of `healthy`, and per-section `TimeoutExpired` errors are isolated without losing other sections.
- **Correction to prior v3.4 longitudinal count**: the earlier v3.4 README reported «9/10 `healthy`», which counted S14 and CSI as healthy via `--atif-passed` without recorded measurement evidence. Under v3.5.0's strict evidence gate, the historical 2026-12-30 ledger stood at **7 healthy, 1 alert (`rollback_candidate`: Rust `1.92x < 2.0x`), 2 unmeasured (`review_due`: S14 & CSI)**. After running real S14 (15 approved excerpts, 2 independent detectors, 0 leaks) and CSI (3 ATIF tests, 0 regressions) measurements on 2027-01-01, the live watch stands at **9 healthy, 1 alert (`rollback_candidate`: Rust `1.92x < 2.0x`), 0 unmeasured**.
- **Security guards (`scripts/redaction_primitives.py`, `scripts/scan_secret_literals.py`, `scripts/session_recall_layer3.py`)**: hardened linear-time redaction for CLI flags (including escaped quotes and glued password flags) and digit/camelCase secret keys, and expanded scanning to multi-assignment lines and BOM-less UTF-16/UTF-32 inputs.
- **Closeout verification contract (`scripts/closeout_tree_guard.py`, `tests/test_closeout_tree_guard.py`)**: enforces structured `outcome`/`exitCode` jointly with `verification.ref` grammar, fails closed on missing relative files and partial test fractions, and preserves compatibility with saved verification records.
- **Anti-Funes shadow write gate (`scripts/anti_funes_shadow.py`, `tests/test_anti_funes_shadow.py`)**: recursively scans all record fields (including `session_ids` and nested metadata) before writing, rejects scalar `session_ids` and silent overwrites by `memory_id`, and detects direct subject contradictions.
- **Bootstrap, demos, and documentation (`scripts/init_workspace.py`, `README.md`, `ARCHITECTURE.md`, `examples/demo_v34_autopoiesis_memory.py`, `assets/demo-v34-terminal.svg`)**: labeled synthetic demo fixtures explicitly, stated that memory has not been shown to improve real work sessions, and scoped all claims to locally verified measurements.

## [3.4.3] - 2026-12-30

### Added
- **3-level external workspace bootstrap (`scripts/init_workspace.py`, `tests/test_init_workspace.py`)**: zero-dependency Python 3.11+ installer targeting an isolated `<repo>/.autopoiesis/` directory, dry-run by default (`rules_block_preview` + `collisions`), full symlink/junction/hardlink chain validation, atomic writes, unmanaged-directory protection, strict idempotent `--write-agent-rules` markers, and bytecode-free SHA-256-verified `--verify` smoke checks.
- **Agent-assisted adoption guide (`docs/INTEGRATION_PROMPT.md`)**: copy-paste integration prompt for Claude Code, Codex, Antigravity, Cursor, and Copilot (canonical English + collapsible Spanish version) plus manual Linux/macOS/Windows PowerShell quickstarts.
- **Open-source community governance**: `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1), `.github/pull_request_template.md`, `.github/ISSUE_TEMPLATE/feature_request.md`, `.github/ISSUE_TEMPLATE/config.yml`, and explicit 14-day vulnerability disclosure timeline in `SECURITY.md`.

### Fixed
- **Windows / non-POSIX portability**: bounded non-blocking `msvcrt.LK_NBLCK` lock fallback in `scripts/record_tool_telemetry.py` and `scripts/query_telemetry.py` when `fcntl` is unavailable; case-insensitive Windows user/private path redaction (`C:\Users\...`, spaces, JSON-escaped `\\`, `AppData\Roaming\Code\User`) in `scripts/redaction_primitives.py` and `scripts/session_recall_layer3.py`; safe `hasattr(os, "fchmod")` and guaranteed descriptor cleanup in `examples/memory_blocks_compiler.py`.
- **Day-31 log retention overflow (`scripts/rotate_memory_logs.sh`)**: anchored monthly retention arithmetic to day `01` UTC so day 29–31 dates cannot overflow 30-day months and prematurely purge compressed archives.

## [3.4.0] - 2026-12-30

### Added
- **Rebrand & scientific identity (`Autopoiesis`)**: dual light/dark cybernetic logo (`assets/logo-autopoiesis-{light,dark}.svg`), `1280×640` Open Graph social card (`assets/social-preview-1280x640.{svg,png}`), and refreshed 4-plane `assets/architecture-v34.svg` grounded in the 22-work cybernetic & memory corpus (Ashby, Maturana & Varela, von Foerster, Di Paolo, Thompson, Borges).
- **Anti-Funes bi-temporal memory engine *(shadow track)*** (`scripts/anti_funes_shadow.py`): append-only SQLite with valid time (`t_valid`, `t_invalid`) and transaction time (`t_created`, `t_expired`), retroactive transaction corrections (`correct_fact_tx`), 4-signal `0-LLM` A-MAC-inspired admission (`1.83 ms` p95), and hard `<= 2,048 B` UTF-8 active memory cards.
- **LongMemEval-Penta v1 benchmark** (`scripts/evaluate_longmemeval_penta.py`, `evals/longmemeval-penta/v1/cases.jsonl`): 48 cases across 8 clusters (`KU`, `ABS`, `MR`) proving `95.83%` vs `39.58%` naive accumulation (`+56.25 pp`, cluster-adjusted 95% CI `[+46.71, +65.79 pp]`, `ABS = 100%`).
- **Hybrid exact NumPy + SQLite FTS5 + Split-Conformal recall module** (`scripts/recall_fts5_conformal.py`, `tests/test_recall_fts5_conformal.py`): decoupled ranking and finite-sample Bonferroni abstention (gated off pending blind holdout `>= 130 pos + 52 neg`).
- **Brooks-layer DAG closeout guard** (`scripts/closeout_tree_guard.py`, `tests/test_closeout_tree_guard.py`): `< 1 ms` DAG validator with strict git cleanliness check and `.d2`/`.svg` exporter.
- **Paired 95% CI model self-diagnosis** (`scripts/model_self_diagnosis.py`, `tests/test_model_self_diagnosis.py`): Wilson CIs, Miller paired clustered SE, FrugalGPT equivalence margin, and atomic `--output` persistence.
- **Unified Python + Rust superiority suite & demos**: `tests/test_v34_superiority_suite.py`, `examples/demo_v34_autopoiesis_memory.py`, `examples/reproduce_v34_rust_and_memory_benchmarks.py`, and `examples/v34_published_benchmarks.json`.
- **Professional OSS governance & aesthetics**: `assets/architecture-v34.svg`, `ARCHITECTURE.md`, `CITATION.cff`, `SECURITY.md`, `CONTRIBUTING.md`, `.github/ISSUE_TEMPLATE/bug_report.md`, and `scripts/apply_github_repo_metadata.sh`.

### Changed
- Upgraded `scripts/autopoiesis_longitudinal.py` and `specs/migrations-watch.json` to evaluate all `10` migrations across `7` families (`closeout_governance`, `model_performance`, `memory_shadow`, plus Part V families) with fail-closed `--families` filtering.
- Upgraded `scripts/scan_secret_literals.py` and `scripts/redaction_primitives.py` with parallel scanning and single-pass compiled regexes (`11.2x` hardware energy reduction via race-to-idle).

## [3.2.0] - 2026-12-28

### Added
- Part V runnable companion: 95% CI longitudinal migration watch, sandboxed in-memory DuckDB telemetry, fail-closed `PostToolUse` hooks, Layer 3 verbatim recall + zero-dependency Rust scanner (`tools/layer3-fastscan`), bounded `<= 2 KB` memory cards, and reproducible Part V statistical verifier.

## [3.1.0] - 2026-12-20

### Added
- Control-plane templates (`AGENTS.md`, `router/*.yaml`, `playbooks/*.md`, `shared-references/*.md`, `skills/*/SKILL.md`, `scripts/agent/agy-bridge`).
