# Contributing to `Autopoiesis` *(formerly `penta-agent`)*

Contributions are welcome provided they uphold the repository's two core engineering standards: **falsifiable verification** and **fail-closed privacy**.

## Core Rules
1. **Every gate must be seen red first:** a test or validator that has never caught a concrete failure proves nothing. Include at least one negative/counterexample test for every new invariant.
2. **Keep the stdlib core dependency-free:** core memory, closeout, longitudinal watch, and benchmark verification scripts must run on Python 3.11+ standard library without requiring API keys, cloud accounts, or external databases. Optional accelerators (`duckdb`, `numpy`, zero-dependency Rust) must degrade gracefully.
3. **Never weaken privacy or redaction:** every PR must pass:
   ```bash
   python3 scripts/scan_secret_literals.py --include-private-ips README.md ARCHITECTURE.md assets/*.svg evals memory playbooks router scripts shared-references skills specs tools/layer3-fastscan/src tools/layer3-fastscan/Cargo.lock
   python3 scripts/scan_secret_literals.py examples tests
   pytest -q tests/
   python3 tests/test_v34_superiority_suite.py
   python3 examples/demo_v34_autopoiesis_memory.py
   python3 examples/reproduce_v34_rust_and_memory_benchmarks.py
   ```
4. **Report negative and exploratory results honestly:** never move thresholds post-hoc to manufacture a green badge.
