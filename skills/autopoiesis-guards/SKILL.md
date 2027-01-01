---
name: autopoiesis-guards
description: Run Level 1 non-suppressible safety guards (fail-closed secret scan, closed DAG closeout verification, and redaction) before commits, PRs, or handoffs.
---

# Autopoiesis Level 1 — Non-Suppressible Guards

Use this skill before committing, pushing, exporting, or closing a multi-step plan in any workspace bootstrapped with `.autopoiesis/`.

## Commands

### 1. Fail-closed secret & private-IP scan
```bash
python3 .autopoiesis/scripts/scan_secret_literals.py --include-private-ips .
```
- **Exit `0`:** clean.
- **Exit `1`:** secret literal, JWT, AWS/GitHub/Google/Slack token, DB URL with credentials, private key, or private IP detected (`FAIL ...`). Fix or remove before proceeding.
- **Exit `2`:** missing path or unreadable file (`UNSCANNED ...`). Never treat exit `2` as clean.
- Note: `.autopoiesis/memory/` is intentionally **scanned** (never silently excluded). Default skips (`target`, `dist`, `build`) print a count to `stderr`; pass `--no-default-excludes` to scan them.

### 2. Closed DAG closeout verification
```bash
python3 .autopoiesis/scripts/closeout_tree_guard.py --tree .autopoiesis/examples/closeout.example.json --git-repo . --strict-git --json
```
- Every node must close in one of three typed terminal states:
  - `verified_green` — requires structured `verification.ref` (`cmd:<cmd>#<exit>`, `test:<suite>#<res>`, `gate:<id>[#<res>]`, `file:<path>[@<sha256>]`, `receipt:<path>`, or `commit:<sha>`), and every dependency in `deps` must also be `verified_green`.
  - `falsified_discarded` — requires non-empty `reason`.
  - `deferred_governed` — requires non-empty `unblock` and `owner`/`approval_ref`.
- **Exit `0`:** `PASS`. **Exit `1`:** `FAIL` with structured issue codes (`open_cord`, `invalid_verification_ref`, `invalid_dependency_state`, `cycle_detected`, `git_dirty`).
- Emergency rollback: `PENTA_CLOSEOUT_GUARD=off`.

## Boundaries
- Never bypass `scan_secret_literals.py` when exit code is `1` or `2`.
- Never write vacuous `verification.ref` strings (`"ok"`, `"done"`, `"trust me"`).
