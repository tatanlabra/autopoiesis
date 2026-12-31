#!/usr/bin/env python3
"""Standalone compiler for bounded (<= 2,048 B UTF-8) project memory cards.

Implements the Letta/MemGPT + Graphiti bi-temporal contract documented in Part V
using pure Python stdlib and `scripts/redaction_primitives.py` + `scripts/scan_secret_literals.py`,
with zero dependency on Qdrant or a host-specific indexer:
- Separates active decisions from `superseded` history and antipatterns.
- Enforces a hard <= 2,048-byte UTF-8 ceiling per Markdown card.
- Runs `elide_data_uris` + `redact` + fail-closed `scan_text(include_private_ips=True)`.
- Signs each card with a SHA-256 fingerprint of the canonical input events.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from redaction_primitives import redact_strict  # noqa: E402
from scan_secret_literals import scan_text  # noqa: E402

MAX_BLOCK_BYTES = 2048
ANTIPATTERN_RE = re.compile(
    r"(?i)\b(?:fail|failed|failure|fallo|antipattern|post-mortem|rollback|superseded|rejected|blocked|leak|regres)\b"
)
INVARIANT_RE = re.compile(
    r"(?i)\b(?:invariant|gate|threshold|p95|lane\s+[bc]|carril\s+[bc]|fail-closed|sha-?256|contract|budget)\b"
)


def _clean_line(text: Any, limit: int = 125) -> str:
    s = redact_strict(text)
    s = " ".join(s.split())
    if len(s) > limit:
        s = s[: limit - 1].rstrip(" ,;:") + "…"
    return s


def _validate_project_name(proj: str) -> str:
    clean = str(proj or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", clean) or ".." in clean:
        raise ValueError(f"invalid project identifier: {proj!r}")
    return clean


def _matches_project(row: dict[str, Any], project: str) -> bool:
    proj = project.lower().strip()
    aliases = {proj, proj.replace("-", "_"), proj.replace("_", "-")}
    declared: list[str] = []
    for field in ("project", "workspace_entry"):
        val = str(row.get(field) or "").lower().strip()
        if val:
            declared.append(val)
    rs = str(row.get("repo_scope") or "").strip().rstrip("/")
    if rs:
        rs_name = Path(rs).name.lower()
        if rs_name:
            declared.append(rs_name)
    # Require at least one project identifier and strict agreement across ALL present fields.
    return bool(declared) and all(val in aliases for val in declared)


def compile_project_block(
    project: str,
    rows: list[dict[str, Any]],
    *,
    max_bytes: int = MAX_BLOCK_BYTES,
) -> dict[str, Any]:
    """Compile a fail-closed, <= max_bytes (hard cap 2,048 B) UTF-8 Markdown card for `project`."""
    if not isinstance(max_bytes, int) or max_bytes <= 0 or max_bytes > MAX_BLOCK_BYTES:
        raise ValueError(f"max_bytes must be between 1 and {MAX_BLOCK_BYTES}, got {max_bytes!r}")
    proj = _validate_project_name(project)
    matched = [r for r in rows if _matches_project(r, proj)]

    superseded_ids = {
        str(r.get("supersedes_id")).strip()
        for r in matched
        if r.get("supersedes_id")
    }

    active_decisions: list[str] = []
    antipatterns: list[str] = []
    invariants: list[str] = []

    for r in matched:
        rid = str(r.get("id") or "")
        summary = _clean_line(r.get("summary") or r.get("title") or "")
        if not summary:
            continue
        date = str(r.get("valid_from") or r.get("timestamp") or "")[:10]
        prefix = f"[{date}] " if date else ""
        is_superseded = bool(r.get("superseded_at")) or bool(r.get("status") == "superseded") or (rid and rid in superseded_ids)
        if is_superseded:
            antipatterns.append(f"- {prefix}(superseded) {summary}")
            continue
        if INVARIANT_RE.search(summary):
            invariants.append(f"- {prefix}{summary}")
        elif ANTIPATTERN_RE.search(summary) or str(r.get("kind") or "") == "antipattern":
            antipatterns.append(f"- {prefix}{summary}")
        else:
            active_decisions.append(f"- {prefix}{summary}")

    canonical_blob = json.dumps(matched, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ledger_sha = hashlib.sha256(canonical_blob).hexdigest()[:16]

    def _render(n_dec: int, n_inv: int, n_anti: int) -> str:
        lines = [
            f"# Project Memory Card: `{proj}`",
            f"<!-- ledger_sha256={ledger_sha} budget_bytes={max_bytes} -->",
            "",
            "## Active Decisions",
            *(active_decisions[:n_dec] or ["- (none)"]),
            "",
            "## Invariants & Gates",
            *(invariants[:n_inv] or ["- (none)"]),
            "",
            "## Antipatterns & Superseded History",
            *(antipatterns[:n_anti] or ["- (none)"]),
            "",
        ]
        return "\n".join(lines)

    n_dec, n_inv, n_anti = len(active_decisions), len(invariants), len(antipatterns)
    md = _render(n_dec, n_inv, n_anti)
    while len(md.encode("utf-8")) > max_bytes and (n_dec + n_inv + n_anti) > 0:
        if n_anti >= n_dec and n_anti > 0:
            n_anti -= 1
        elif n_dec >= n_inv and n_dec > 0:
            n_dec -= 1
        elif n_inv > 0:
            n_inv -= 1
        md = _render(n_dec, n_inv, n_anti)

    if len(md.encode("utf-8")) > max_bytes:
        raise ValueError(f"Header alone exceeds max_bytes={max_bytes}")

    findings = scan_text(Path(f"{proj}.md"), md, include_private_ips=True)
    if findings:
        raise ValueError(f"Fail-closed secret scanner blocked card for {proj}: {findings[:3]}")

    return {
        "project": proj,
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "ledger_sha256": ledger_sha,
        "bytes_utf8": len(md.encode("utf-8")),
        "max_bytes": max_bytes,
        "counts": {
            "matched_events": len(matched),
            "active_decisions": n_dec,
            "invariants": n_inv,
            "antipatterns_or_superseded": n_anti,
        },
        "markdown": md,
    }


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    closed = False
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            closed = True
            fh.write(text)
        os.replace(tmp_name, path)
    except Exception:
        if not closed:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--events", type=Path, required=True, help="JSONL file of project memory events")
    p.add_argument("--project", required=True, help="Project identifier to compile")
    p.add_argument("--out", type=Path, help="Optional output Markdown path (mode 0600)")
    p.add_argument("--max-bytes", type=int, default=MAX_BLOCK_BYTES)
    args = p.parse_args(argv)

    rows = [
        json.loads(line)
        for line in args.events.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    result = compile_project_block(args.project, rows, max_bytes=args.max_bytes)
    if args.out:
        _atomic_write(args.out, result["markdown"])
        print(json.dumps({k: v for k, v in result.items() if k != "markdown"}, indent=2))
    else:
        print(result["markdown"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
