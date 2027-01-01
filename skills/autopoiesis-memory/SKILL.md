---
name: autopoiesis-memory
description: Operate Level 2 Anti-Funes bi-temporal shadow memory (<= 2 KB active startup card, inline writes with conflict detection, cross-agent handoff cards, project aliases, and Layer 3 redacted verbatim session recall).
---

# Autopoiesis Level 2 — Anti-Funes Memory & Layer 3 Recall

Use this skill at session start (to load active invariants and falsified branches), when recording or superseding a decision, when handing off to another agent, or when searching past sessions verbatim.

## Session Start (Load Active Card `<= 2,048 B`)
```bash
python3 .autopoiesis/scripts/anti_funes_shadow.py retentive-block \
  --db .autopoiesis/memory/shadow.sqlite3 --max-bytes 2048
```
- Reserves byte quotas for `Invariants [!]` and `Falsified Branches [-]` and prints an explicit omission notice if active rows overflow `2,048 B`.
- Defaults to `as_of = now` (UTC) so future-dated rules never displace today's active rules.

## Recording & Superseding Rules (Fail-Closed Secret Guard + Conflict Check)
```bash
python3 .autopoiesis/scripts/anti_funes_shadow.py add \
  --db .autopoiesis/memory/shadow.sqlite3 \
  --kind decision \
  --title "Use SQLite WAL mode for local shadow store" \
  --text "Enable PRAGMA journal_mode=WAL for concurrent readers without external servers." \
  --source-ref "docs/arch.md:12" \
  --discard-condition "If multi-host concurrent writes become mandatory." \
  --session-id "$SESSION_ID" \
  --check-conflicts --json
```
- **Allowed `--kind` values:** `invariant`, `post_mortem`, `decision`, `falsified_branch`, `lesson`, `context`, `preference`, `transient_note` (unknown kinds are rejected fail-closed).
- **Exit `2`:** secret detected — rejected before SQLite write (never silently mutates text).
- **Exit `3`** (with `--fail-on-conflict`): similar active memory exists; re-run with `--supersedes <memory_id>` to supersede cleanly without `DELETE`.
- Repeating a lesson across `>= 2` distinct `--session-id` values with `--discard-condition` promotes `eigen_status` from `staging_only` to `eigen_promoted`.

## Querying History & Project Aliases
```bash
# Current active facts (default as_of = now UTC)
python3 .autopoiesis/scripts/anti_funes_shadow.py query \
  --db .autopoiesis/memory/shadow.sqlite3 --query "WAL SQLite" --json

# Historical point-in-time query (valid time + transaction time)
python3 .autopoiesis/scripts/anti_funes_shadow.py query \
  --db .autopoiesis/memory/shadow.sqlite3 --query "cache policy" \
  --as-of 2026-06-15T00:00:00Z --as-of-tx 2026-06-20T00:00:00Z --json

# Register an alias after renaming a project/component
python3 .autopoiesis/scripts/anti_funes_shadow.py alias-add \
  --db .autopoiesis/memory/shadow.sqlite3 --alias old-name --target new-name --json
```

## Cross-Agent Handoff Card (`<= 1,536 B` + SHA-256)
```bash
python3 .autopoiesis/scripts/anti_funes_shadow.py handoff-card \
  --db .autopoiesis/memory/shadow.sqlite3 --max-bytes 1536
```

## Layer 3 Verbatim Session Recall (Fail-Closed Redaction)
```bash
# Outputs JSON directly (do not pass --json)
python3 .autopoiesis/scripts/session_recall_layer3.py sessions --limit 10
python3 .autopoiesis/scripts/session_recall_layer3.py scan "rollback" --limit 5
```
- Override log directories cleanly via `--claude-root`, `--codex-root`, `--gemini-root`.
