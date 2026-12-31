#!/usr/bin/env bash
# Configure GitHub repository "About" description, homepage URL, and topics for tatanlabra/autopoiesis.
# Defaults to --dry-run (prints exact gh command without mutating remote GitHub metadata).
# Pass --apply only after explicit human authorization to update remote GitHub metadata.
set -euo pipefail

REPO="tatanlabra/autopoiesis"
DESCRIPTION="Operational Closure, Bi-Temporal Memory, and Falsifiable Verification for Multi-Agent Systems (formerly penta-agent) — 0-LLM A-MAC, <=2 KB retention, 95% CI & RAPL gates"
HOMEPAGE="https://3cucharadas.cl"
TOPICS=(
  "multi-agent"
  "agent-memory"
  "autopoiesis"
  "cybernetics"
  "rust"
  "python"
  "duckdb"
  "sqlite-fts5"
  "conformal-prediction"
  "benchmarking"
  "confidence-intervals"
  "llm-agents"
)

if [[ $# -gt 1 ]]; then
  echo "Too many arguments: pass at most one flag (--dry-run | --apply | --help)" >&2
  exit 2
fi

MODE="dry-run"
case "${1:-}" in
  ""|--dry-run) if [[ $# -gt 1 ]]; then
  echo "Too many arguments: pass at most one flag (--dry-run | --apply | --help)" >&2
  exit 2
fi

MODE="dry-run" ;;
  --apply) MODE="apply" ;;
  -h|--help)
    echo "Usage: $0 [--dry-run | --apply]"
    exit 0
    ;;
  *)
    echo "Unknown argument: $1" >&2
    exit 2
    ;;
esac

CMD=(gh repo edit "$REPO" --description "$DESCRIPTION" --homepage "$HOMEPAGE")
for topic in "${TOPICS[@]}"; do
  CMD+=(--add-topic "$topic")
done

if [[ "$MODE" == "dry-run" ]]; then
  echo "[dry-run] Current remote metadata:"
  gh repo view "$REPO" --json name,description,homepageUrl,repositoryTopics 2>/dev/null || true
  echo ""
  echo "[dry-run] Command ready for --apply:"
  printf ' %q' "${CMD[@]}"
  echo ""
  exit 0
fi

"${CMD[@]}"
echo "[apply] Updated remote GitHub About/Homepage/Topics for $REPO."
gh repo view "$REPO" --json name,description,homepageUrl,repositoryTopics
