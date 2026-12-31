# Security & Privacy Policy

`Autopoiesis` *(formerly `penta-agent`)* is designed around a strict **local-first, fail-closed privacy boundary**.

## Built-In Safeguards
1. **Zero secrets in version control:** `scripts/scan_secret_literals.py` sweeps tokens, API keys, private keys, and RFC 1918 / RFC 6598 private IPs.
2. **Fail-closed redaction on every recall & telemetry surface:** `scripts/redaction_primitives.py` strips data URIs, bearer tokens, inline credentials (`-pPASS`), and private hosts before emitting text or writing `0600` ledgers.
3. **Sandboxed analytics:** `scripts/query_telemetry.py` executes in-memory DuckDB with `enable_external_access=false`, `lock_configuration=true`, and single-`SELECT` validation.
4. **Public/private export boundary:** this public companion is synced solely through an allowlist-driven exporter that blocks personal paths, internal hostnames, and credential literals before any release.

## Reporting a Vulnerability
If you discover a secret-redaction bypass, path-traversal bug, or sandbox escape in any script or Rust binary in this repository, please open a minimal issue (without posting real credentials) or contact the maintainer via GitHub security advisories.
