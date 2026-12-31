# Contributing to `Autopoiesis` *(formerly `penta-agent`)*

Contributions, bug reports, Windows/macOS portability reports, and counterexamples are warmly welcome. The easiest way to get a PR merged quickly is to match the repository's two core habits: **falsifiable verification** (show the test failing before your fix) and **fail-closed privacy** (never leak secrets or personal paths).

## Quick Path for Your First PR

1. **Pick a concrete failure mode or improvement:** e.g., a native Windows/macOS edge case, a redaction bypass, a clearer benchmark verifier, or a small ergonomics fix in `scripts/init_workspace.py`.
2. **Write a minimal test that catches it first (`RED → GREEN`):** a gate or test that has never been seen failing proves nothing. Include at least one negative test or counterexample for every new invariant.
3. **Run the full verification suite locally** (zero API keys needed) and paste the sanitized output into the PR checklist.

## Core Engineering Rules

1. **Every gate must be seen red first:** prove your new check actually fails when the invariant is broken, then passes once fixed.
2. **Keep the stdlib core dependency-free:** core memory, closeout, workspace bootstrap, and benchmark verification scripts must run on Python 3.11+ standard library without requiring API keys, cloud accounts, or external databases. Optional accelerators (`duckdb`, `numpy`, zero-dependency Rust) must degrade gracefully when absent.
3. **Never weaken privacy or redaction:** every PR must pass the exact secret/IP sweep and test suite below:
   ```bash
   python3 scripts/scan_secret_literals.py --include-private-ips README.md ARCHITECTURE.md CHANGELOG.md CITATION.cff CODE_OF_CONDUCT.md SECURITY.md CONTRIBUTING.md .github docs assets/logo-autopoiesis-light.svg assets/logo-autopoiesis-dark.svg assets/social-preview-1280x640.svg assets/architecture-v34.svg assets/demo-v34-terminal.svg evals memory playbooks router scripts shared-references skills specs tools/layer3-fastscan/src tools/layer3-fastscan/Cargo.lock
   python3 scripts/scan_secret_literals.py examples tests
   pytest -q tests/
   python3 scripts/render_terminal_demo_svg.py --check --out assets/demo-v34-terminal.svg
   python3 examples/demo_v34_autopoiesis_memory.py
   python3 examples/reproduce_v34_rust_and_memory_benchmarks.py
   ```
4. **Report negative and exploratory results honestly:** never move thresholds post-hoc to manufacture a green badge, and state clearly what was tested live versus simulated.
