---
name: autopoiesis-watch
description: Operate Level 3 empirical telemetry, verified model-outcome logging, and 95% CI paired model self-diagnosis in workspaces bootstrapped with .autopoiesis/.
---

# Autopoiesis Level 3 — Telemetry & 95% CI Watch

Use this skill to wire portable tool telemetry hooks, log verified model outcomes (always backed by `--evidence-ref`), and run Wilson + Miller clustered paired 95% CI comparisons.

## 1. Wire Tool Telemetry Hooks
Inspect `.autopoiesis/examples/hooks-telemetry-template.json` (pre-templated by `init_workspace.py` to your workspace `.autopoiesis/scripts/` path and repo bucket) and paste the snippet for Claude Code, Codex CLI, or Gemini/Antigravity.

Query collected telemetry (requires optional `duckdb`):
```bash
python3 .autopoiesis/scripts/query_telemetry.py --root .autopoiesis \
  --sql "SELECT agent, COUNT(*) AS calls FROM v_tool_telemetry_dedup GROUP BY 1" --json
```

## 2. Record a Verified Model Run (`--evidence-ref` required)
```bash
python3 .autopoiesis/scripts/model_self_diagnosis.py record \
  --performance-log .autopoiesis/memory/model-performance.jsonl \
  --arm "claude:sonnet:medium" \
  --outcome success \
  --cluster "pr-142" \
  --evidence-ref "test:pytest#42/42" \
  --quality-score 0.95 \
  --cost-usd 0.04 --json
```
- Never log `success` merely because a session exited cleanly; always attach a structured `--evidence-ref` (`test:...`, `cmd:...#0`, `gate:...`, or `human:...`).

## 3. Diagnose & Compare Model Arms (Wilson + Miller 95% CI)
```bash
python3 .autopoiesis/scripts/model_self_diagnosis.py \
  --performance-log .autopoiesis/memory/model-performance.jsonl \
  --compare "claude:opus:high" "claude:sonnet:medium" \
  --metric quality_score --json
```
- Respects `INSUFFICIENT_SAMPLE` when `< min_samples` or `< min_clusters`. Never promote a cheaper arm without paired clustered CI evidence.
