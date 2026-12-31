## Summary

Briefly describe what changed and which failure mode, benchmark, or adoption gap it addresses.

## Type of Change

- [ ] Bug fix (non-breaking change fixing a verified defect)
- [ ] Feature / improvement (keeps zero-dependency stdlib core intact unless justified)
- [ ] Documentation / integration guide / examples
- [ ] Benchmark / statistical verifier update

## Falsifiable Verification (Required)

Paste the exact commands and observed results (red -> green where applicable):

```bash
# Example:
python3 scripts/scan_secret_literals.py --include-private-ips README.md ARCHITECTURE.md docs scripts
pytest -q tests/
python3 examples/demo_v34_autopoiesis_memory.py
```

## Checklist

- [ ] No real secrets, tokens, private IPs, personal emails, or local home paths (`/home/...`, `/Users/...`, `C:\Users\...`) were introduced.
- [ ] New behavior is covered by minimal, falsifiable tests (including regression tests for bug fixes).
- [ ] Epistemic scope is stated honestly (distinguishing verified local runs, simulated fallbacks, and untested platforms).
- [ ] `CHANGELOG.md` and relevant documentation (`README.md` / `ARCHITECTURE.md` / `docs/INTEGRATION_PROMPT.md`) are updated if user-facing behavior changed.
