#!/usr/bin/env python3
"""Bootstrap Autopoiesis modules cleanly into an external project workspace.

Zero external dependencies (Python 3.11+ stdlib only; Linux, macOS, Windows/WSL2).
Installs strictly into an isolated `<target>/.autopoiesis/` directory (reversible by
deleting `.autopoiesis/` and removing any optional delimited agent-rules block) and
defaults to `--dry-run` unless `--apply` is passed.

Progressive adoption levels:
  Level 1 (Brooks Guards)       : fail-closed secret scanner + DAG closeout guard
  Level 2 (Anti-Funes Shadow)   : Level 1 + bi-temporal SQLite memory + <= 2 KB active card
  Level 3 (Telemetry & 95% CI)  : Level 2 + portable telemetry + hooks template + 95% CI model diagnosis
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent

# Mapping: level -> tuple of (source_rel_path_in_autopoiesis, dest_rel_path_inside_.autopoiesis)
# Every file listed here is strictly self-contained inside `<target>/.autopoiesis/`.
LEVEL_FILES: dict[int, tuple[tuple[str, str], ...]] = {
    1: (
        ("scripts/redaction_primitives.py", "scripts/redaction_primitives.py"),
        ("scripts/scan_secret_literals.py", "scripts/scan_secret_literals.py"),
        ("scripts/closeout_tree_guard.py", "scripts/closeout_tree_guard.py"),
    ),
    2: (
        ("scripts/anti_funes_shadow.py", "scripts/anti_funes_shadow.py"),
        ("examples/memory_blocks_compiler.py", "scripts/memory_blocks_compiler.py"),
    ),
    3: (
        ("scripts/record_tool_telemetry.py", "scripts/record_tool_telemetry.py"),
        ("scripts/query_telemetry.py", "scripts/query_telemetry.py"),
        ("scripts/telemetry_provenance.py", "scripts/telemetry_provenance.py"),
        ("scripts/model_self_diagnosis.py", "scripts/model_self_diagnosis.py"),
        ("specs/telemetry-views.sql", "specs/telemetry-views.sql"),
        ("examples/hooks-telemetry-template.json", "examples/hooks-telemetry-template.json"),
    ),
}

LEVEL_LABELS = {
    1: "Level 1 — Brooks Guards (secret scan + closed DAG verification)",
    2: "Level 2 — Anti-Funes Shadow Memory (bi-temporal SQLite + <= 2 KB active card)",
    3: "Level 3 — Operational Telemetry, Hooks Template & 95% CI Model Diagnosis",
}

MARKER_START_RE = re.compile(r"<!-- AUTOPOIESIS:START(?:\s+[^>]*)? -->")
MARKER_END_RE = re.compile(r"<!-- AUTOPOIESIS:END -->")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction):
        try:
            if is_junction():
                return True
        except OSError:
            return True
    return False


def _validate_path_chain_inside(root: Path, candidate: Path, *, allow_existing_file: bool = True) -> None:
    """Walk every component from root down to candidate; reject symlinks, junctions, hardlinks, and escapes."""
    root_resolved = root.resolve(strict=True)
    if candidate.is_absolute():
        try:
            rel = candidate.relative_to(root_resolved)
        except ValueError as exc:
            raise ValueError(f"Path escapes target workspace: {candidate}") from exc
    else:
        rel = candidate
    if any(part in ("..", "") for part in rel.parts):
        raise ValueError(f"Path traversal rejected: {candidate}")

    cur = root_resolved
    for part in rel.parts:
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            raise ValueError(f"Refusing to traverse or write symlink/junction: {cur.relative_to(root_resolved).as_posix()}")
        if cur.exists():
            try:
                st = os.lstat(cur)
            except OSError as exc:
                raise ValueError(f"Cannot stat target path {cur}: {exc}") from exc
            if cur == root_resolved / rel and os.path.isfile(cur):
                if not allow_existing_file:
                    raise ValueError(f"Unexpected existing file: {cur}")
                if st.st_nlink > 1:
                    raise ValueError(f"Refusing to overwrite hardlinked file: {cur.relative_to(root_resolved).as_posix()}")
            elif cur != root_resolved / rel and not os.path.isdir(cur):
                raise ValueError(f"Non-directory path component blocks install: {cur.relative_to(root_resolved).as_posix()}")

    # Final containment check via strict-false resolution
    resolved_leaf = (root_resolved / rel).resolve(strict=False)
    if not resolved_leaf.is_relative_to(root_resolved):
        raise ValueError(f"Resolved path escapes target workspace: {candidate}")


def _atomic_write_bytes(dest: Path, data: bytes, *, root: Path) -> None:
    """Atomically write bytes to dest after validating the entire path chain inside root."""
    _validate_path_chain_inside(root, dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _validate_path_chain_inside(root, dest.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    closed = False
    try:
        with os.fdopen(fd, "wb") as fh:
            closed = True
            fh.write(data)
        os.replace(tmp_name, dest)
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


def collect_plan_files(level: int) -> list[tuple[str, str]]:
    if level not in (1, 2, 3):
        raise ValueError(f"Unsupported level: {level} (expected 1, 2, or 3)")
    items: list[tuple[str, str]] = []
    for lv in range(1, level + 1):
        items.extend(LEVEL_FILES[lv])
    return items


def resolve_safe_target(target_arg: str) -> Path:
    raw = Path(target_arg).expanduser()
    if not raw.exists() or not raw.is_dir():
        raise ValueError(f"Target directory does not exist: {raw}")
    if _is_reparse_or_symlink(raw):
        raise ValueError(f"Refusing to install into symlinked target directory: {raw}")
    resolved = raw.resolve(strict=True)
    source_root = REPO_ROOT.resolve(strict=True)
    if resolved.is_relative_to(source_root):
        raise ValueError("Refusing to install into the autopoiesis source repository or any subdirectory of it.")
    return resolved


def resolve_safe_rules_path(target_root: Path, rel_path: str) -> Path:
    candidate = Path(rel_path)
    if candidate.is_absolute():
        raise ValueError(f"--write-agent-rules must be relative to target: {rel_path}")
    dest = target_root / candidate
    _validate_path_chain_inside(target_root, dest)
    return dest


def inspect_existing_install(install_dir: Path, plan_files: list[tuple[str, str]]) -> dict[str, Any]:
    """Check ownership and detect local modifications before overwriting an existing `.autopoiesis/`."""
    if not install_dir.exists():
        return {"exists": False, "managed": True, "collisions": [], "manifest": None}
    if not install_dir.is_dir():
        raise ValueError(".autopoiesis exists and is not a directory.")

    manifest_path = install_dir / "install-manifest.json"
    if not manifest_path.is_file():
        return {
            "exists": True,
            "managed": False,
            "collisions": [".autopoiesis/ (missing install-manifest.json — pre-existing unmanaged directory)"],
            "manifest": None,
        }
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("schema_version") != 1 or not isinstance(manifest.get("files"), list):
            raise ValueError("invalid schema")
    except Exception:
        return {
            "exists": True,
            "managed": False,
            "collisions": [".autopoiesis/install-manifest.json (unreadable or invalid manifest)"],
            "manifest": None,
        }

    recorded = {str(entry.get("dest")): str(entry.get("sha256")) for entry in manifest["files"] if isinstance(entry, dict)}
    collisions: list[str] = []
    for _src_rel, dest_rel in plan_files:
        dest_path = install_dir / dest_rel
        if dest_path.is_file():
            cur_sha = _sha256_file(dest_path)
            if dest_rel not in recorded:
                collisions.append(f".autopoiesis/{dest_rel} (untracked pre-existing file)")
            elif cur_sha != recorded[dest_rel]:
                collisions.append(f".autopoiesis/{dest_rel} (locally modified since install)")
    return {"exists": True, "managed": True, "collisions": collisions, "manifest": manifest}


def build_agent_rules_block(level: int) -> str:
    py_cmd = "py -3" if platform.system() == "Windows" else "python3"
    lines = [
        f"<!-- AUTOPOIESIS:START level={level} -->",
        f"## Autopoiesis Verification & Memory Guardrails (Level {level})",
        "",
        "Local modules live in `.autopoiesis/` (see `.autopoiesis/README.md` for full 2-step rollback instructions).",
        "",
        "- **Before commits or handoffs (Level 1):** run fail-closed secret scan and verify closed execution DAGs:",
        "  ```bash",
        f"  {py_cmd} .autopoiesis/scripts/scan_secret_literals.py .",
        f"  {py_cmd} .autopoiesis/scripts/closeout_tree_guard.py --tree closeout.json --json",
        "  ```",
    ]
    if level >= 2:
        lines.extend(
            [
                "- **Bi-temporal shadow memory (Level 2):** store decisions, invariants, and failed branches in `.autopoiesis/memory/shadow.sqlite3` (append-only, `<= 2,048 B` active startup card):",
                "  ```bash",
                f"  {py_cmd} .autopoiesis/scripts/anti_funes_shadow.py retentive-block --db .autopoiesis/memory/shadow.sqlite3 --max-bytes 2048",
                "  ```",
            ]
        )
    if level >= 3:
        lines.extend(
            [
                "- **Operational telemetry & 95% CI diagnosis (Level 3):** wire tool hooks from `.autopoiesis/examples/hooks-telemetry-template.json` into `.autopoiesis/memory/tool-telemetry.jsonl` and evaluate paired runs in `.autopoiesis/memory/model-performance.jsonl`:",
                "  ```bash",
                f"  {py_cmd} .autopoiesis/scripts/model_self_diagnosis.py --performance-log .autopoiesis/memory/model-performance.jsonl --json",
                "  ```",
            ]
        )
    lines.extend(
        [
            "- **Epistemic rule:** treat every agent output as an unverified candidate until an external verifier (tests, scanner, or closeout guard) clears it.",
            "<!-- AUTOPOIESIS:END -->",
        ]
    )
    return "\n".join(lines) + "\n"


def upsert_agent_rules_text(existing: str, block: str) -> tuple[str, str]:
    """Insert or replace one strictly validated delimited Autopoiesis block without mutating surrounding user text."""
    starts = list(MARKER_START_RE.finditer(existing))
    ends = list(MARKER_END_RE.finditer(existing))
    if len(starts) == 0 and len(ends) == 0:
        if not existing.strip():
            return block, "created"
        sep = "\n\n" if not existing.endswith("\n\n") else ""
        if existing.endswith("\n") and not existing.endswith("\n\n"):
            sep = "\n"
        return existing + sep + block, "appended"
    if len(starts) != 1 or len(ends) != 1 or starts[0].end() > ends[0].start():
        raise ValueError(
            f"Malformed Autopoiesis markers (found {len(starts)} START and {len(ends)} END markers; "
            "expected 0 or 1 ordered, non-nested pair)."
        )
    updated = existing[: starts[0].start()] + block.rstrip("\n") + existing[ends[0].end() :]
    if not updated.endswith("\n"):
        updated += "\n"
    return updated, "updated"


def build_internal_readme(level: int, copied: list[dict[str, Any]]) -> str:
    rows = "\n".join(f"- `{item['dest']}`" for item in copied)
    return (
        f"# Local Autopoiesis Workspace (`Level {level}`)\n\n"
        f"Installed by `autopoiesis/scripts/init_workspace.py` ({LEVEL_LABELS[level]}).\n\n"
        "## Installed Files\n\n"
        f"{rows}\n\n"
        "## Rollback (2 Steps)\n\n"
        "1. Delete `.autopoiesis/` (warning: back up `.autopoiesis/memory/` first if you want to keep accumulated shadow memory or telemetry):\n"
        "   - Linux / macOS / WSL2: `rm -rf .autopoiesis`\n"
        "   - Windows PowerShell: `Remove-Item -Recurse -Force .autopoiesis`\n"
        "2. If you opted into `--write-agent-rules`, remove the `<!-- AUTOPOIESIS:START ... -->` .. "
        "`<!-- AUTOPOIESIS:END -->` block from your agent instructions file.\n"
    )


def verify_installation_integrity(install_dir: Path, level: int) -> tuple[bool, str]:
    """Verify `.autopoiesis/install-manifest.json` and file SHA-256 hashes against trusted REPO_ROOT before running."""
    manifest_path = install_dir / "install-manifest.json"
    if not manifest_path.is_file():
        return False, "Missing .autopoiesis/install-manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"Unreadable install-manifest.json: {exc}"
    if manifest.get("schema_version") != 1 or not isinstance(manifest.get("files"), list):
        return False, "Invalid install-manifest.json schema"

    installed_level = int(manifest.get("level") or 0)
    if installed_level < level:
        return False, f"Installed level ({installed_level}) is lower than requested verification level ({level})"

    recorded = {str(e.get("dest")): (str(e.get("src")), str(e.get("sha256"))) for e in manifest["files"] if isinstance(e, dict)}
    for src_rel, dest_rel in collect_plan_files(level):
        dest_path = install_dir / dest_rel
        src_path = REPO_ROOT / src_rel
        if not dest_path.is_file():
            return False, f"Missing installed file: .autopoiesis/{dest_rel}"
        if _is_reparse_or_symlink(dest_path):
            return False, f"Refusing to verify symlinked file: .autopoiesis/{dest_rel}"
        rec = recorded.get(dest_rel)
        if not rec or rec[0] != src_rel:
            return False, f"Manifest mismatch for .autopoiesis/{dest_rel}"
        actual_sha = _sha256_file(dest_path)
        trusted_sha = _sha256_file(src_path)
        if actual_sha != rec[1] or actual_sha != trusted_sha:
            return False, f"Integrity mismatch (modified or tampered): .autopoiesis/{dest_rel}"
    return True, f"Verified {len(collect_plan_files(level))} installed files against manifest and trusted source"


def verify_installation(install_dir: Path, level: int) -> dict[str, Any]:
    """Run real read-only smoke checks (with PYTHONDONTWRITEBYTECODE=1) against verified modules in `.autopoiesis/`."""
    checks: list[dict[str, Any]] = []
    ok_int, detail_int = verify_installation_integrity(install_dir, level)
    checks.append({"name": "integrity_manifest_and_source_sha256", "ok": ok_int, "detail": detail_int})
    if not ok_int:
        return {"ok": False, "checks": checks}

    scripts_dir = install_dir / "scripts"
    py = sys.executable
    sub_env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}

    # 1. Secret scan on installed scripts (Level 1+)
    r_scan = subprocess.run(
        [py, "-B", str(scripts_dir / "scan_secret_literals.py"), "--include-private-ips", str(scripts_dir)],
        capture_output=True,
        text=True,
        env=sub_env,
        check=False,
    )
    checks.append({
        "name": "level1_secret_scan",
        "ok": r_scan.returncode == 0,
        "detail": (r_scan.stdout or r_scan.stderr).strip()[:200],
    })

    # 2. Closeout DAG guard ROJO -> VERDE on temporary JSON (Level 1+)
    with tempfile.TemporaryDirectory(prefix="autopoiesis-verify-") as td:
        tmp = Path(td)
        open_json = tmp / "open.json"
        closed_json = tmp / "closed.json"
        open_json.write_text(
            json.dumps({"title": "VerifyOpen", "nodes": [{"id": "T1", "title": "Open", "status": "open", "deps": []}]}),
            encoding="utf-8",
        )
        closed_json.write_text(
            json.dumps({
                "title": "VerifyClosed",
                "nodes": [
                    {
                        "id": "T1",
                        "title": "Verified step",
                        "status": "verified_green",
                        "deps": [],
                        "verification": {"kind": "test", "ref": "smoke"},
                    }
                ],
            }),
            encoding="utf-8",
        )
        r_open = subprocess.run(
            [py, "-B", str(scripts_dir / "closeout_tree_guard.py"), "--tree", str(open_json), "--json"],
            capture_output=True,
            text=True,
            env=sub_env,
            check=False,
        )
        r_closed = subprocess.run(
            [py, "-B", str(scripts_dir / "closeout_tree_guard.py"), "--tree", str(closed_json), "--json"],
            capture_output=True,
            text=True,
            env=sub_env,
            check=False,
        )
        checks.append({
            "name": "level1_closeout_dag_guard",
            "ok": r_open.returncode != 0 and r_closed.returncode == 0,
            "detail": f"open_rc={r_open.returncode} closed_rc={r_closed.returncode}",
        })

        # 3. Anti-Funes bi-temporal shadow smoke test (Level 2+)
        if level >= 2:
            probe_l2 = (
                f"import pathlib, sys; sys.path.insert(0, {str(scripts_dir)!r}); "
                "import anti_funes_shadow as afs; "
                f"db = pathlib.Path({str(tmp / 'shadow.sqlite3')!r}); "
                "ing = afs.ingest_candidates(db, [{"
                "'memory_id':'init-01','kind':'decision','title':'Bootstrap check',"
                "'text':'Decision: enable Autopoiesis shadow memory verify check.',"
                "'source_ref':'init:verify','t_valid':'2026-12-30T00:00:00Z','t_created':'2026-12-30T00:00:00Z'}]); "
                "blk = afs.build_retentive_block(db, max_bytes=2048); "
                "assert ing['admitted'] == 1 and blk['bytes_utf8'] <= 2048, (ing, blk); "
                "print(f'admitted=1 bytes={blk[\"bytes_utf8\"]}')"
            )
            r_l2 = subprocess.run([py, "-B", "-c", probe_l2], capture_output=True, text=True, env=sub_env, check=False)
            checks.append({
                "name": "level2_anti_funes_bitemporal",
                "ok": r_l2.returncode == 0,
                "detail": (r_l2.stdout or r_l2.stderr).strip()[:200],
            })

        # 4. Portable telemetry write + real paired 95% CI model diagnosis (Level 3, stdlib-only!)
        if level >= 3:
            probe_l3 = (
                f"import json, pathlib, sys; sys.path.insert(0, {str(scripts_dir)!r}); "
                "import record_tool_telemetry as rtt, model_self_diagnosis as msd; "
                f"tmp = pathlib.Path({str(tmp)!r}); "
                "mem = tmp / 'memory'; mem.mkdir(parents=True, exist_ok=True); "
                "t = mem / 'tool-telemetry.jsonl'; "
                "rec = rtt.adapt_claude_payload({'session_id':'init','tool_use_id':'t1','tool_name':'Bash',"
                "'tool_input':{'command':'python -V'},'tool_response':{'exit_code':0}}); "
                "assert rtt.append_telemetry_locked(t, rec) is True and len(t.read_text(encoding='utf-8').splitlines()) == 1; "
                "perf = mem / 'perf.jsonl'; rows = []; "
                "\nfor c in range(4):\n"
                "  for i in range(4):\n"
                "    pid = f'p-{c}-{i}'\n"
                "    rows.append(json.dumps({'timestamp':'2026-12-30T12:00:00Z','event_type':'runtime','provider':'gemini','model':'heavy','role':'review','status':'success','latency_ms':4000,'cost_usd':0.08,'task_id':pid,'quality_score':0.90,'metadata':{'effort':'high','cluster_id':f'cl-{c}','pair_id':pid,'model_verified':True}}))\n"
                "    rows.append(json.dumps({'timestamp':'2026-12-30T12:00:00Z','event_type':'runtime','provider':'gemini','model':'cheap','role':'review','status':'success','latency_ms':1200,'cost_usd':0.02,'task_id':pid,'quality_score':0.92,'metadata':{'effort':'medium','cluster_id':f'cl-{c}','pair_id':pid,'model_verified':True}}))\n"
                "perf.write_text('\\n'.join(rows)+'\\n', encoding='utf-8'); "
                "diag = msd.diagnose(perf, min_samples=10, min_clusters=3, compare=('gemini:heavy:high:review','gemini:cheap:medium:review'), metric='quality_score'); "
                "assert diag['overall_status'] == 'SUFFICIENT' and diag['comparison']['frugal_recommendation'] == 'ADOPT_B_NON_INFERIOR_CHEAPER', diag; "
                "print(f\"telemetry=1 diagnosis={diag['overall_status']}:{diag['comparison']['frugal_recommendation']}\")"
            )
            r_l3 = subprocess.run([py, "-B", "-c", probe_l3], capture_output=True, text=True, env=sub_env, check=False)
            checks.append({
                "name": "level3_telemetry_and_diagnosis",
                "ok": r_l3.returncode == 0,
                "detail": (r_l3.stdout or r_l3.stderr).strip()[:200],
            })

            # Optional DuckDB SQL views check (skipped cleanly in stdlib-only environments)
            if importlib.util.find_spec("duckdb") is not None:
                probe_sql = (
                    f"import pathlib, sys; sys.path.insert(0, {str(scripts_dir)!r}); "
                    "import query_telemetry as qt; "
                    f"tmp = pathlib.Path({str(tmp)!r}); "
                    "specs = tmp / 'specs'; specs.mkdir(exist_ok=True); "
                    f"(specs / 'telemetry-views.sql').write_text(pathlib.Path({str(install_dir / 'specs' / 'telemetry-views.sql')!r}).read_text(encoding='utf-8'), encoding='utf-8'); "
                    "con, meta = qt.open_telemetry_connection(tmp); "
                    "_, rows, _ = qt.execute_readonly_sql(con, 'SELECT COUNT(*) FROM v_tool_telemetry_dedup'); "
                    "con.close(); "
                    "assert not meta['degraded'] and rows[0][0] == 1, (meta, rows); "
                    "print('duckdb_sql_rows=1')"
                )
                r_sql = subprocess.run([py, "-B", "-c", probe_sql], capture_output=True, text=True, env=sub_env, check=False)
                checks.append({
                    "name": "level3_optional_duckdb_views",
                    "ok": r_sql.returncode == 0,
                    "detail": (r_sql.stdout or r_sql.stderr).strip()[:200],
                })
            else:
                checks.append({
                    "name": "level3_optional_duckdb_views",
                    "ok": True,
                    "skipped": True,
                    "detail": "optional duckdb not installed (pip install duckdb to enable SQL views)",
                })

    return {
        "ok": all(c["ok"] for c in checks),
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bootstrap Autopoiesis modules into an external project workspace (.autopoiesis/)."
    )
    parser.add_argument("--target", required=True, help="Path to the external project directory.")
    parser.add_argument("--level", type=int, choices=(1, 2, 3), default=1, help="Adoption level: 1, 2, or 3 (default: 1).")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without writing files (default mode).")
    parser.add_argument("--apply", action="store_true", help="Write modules into <target>/.autopoiesis/.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow overwriting locally modified managed files or an existing unmanaged .autopoiesis/ directory.",
    )
    parser.add_argument(
        "--write-agent-rules",
        action="append",
        default=[],
        metavar="REL_PATH",
        help="Optional relative path inside target (e.g. AGENTS.md, CLAUDE.md, GEMINI.md) to upsert a delimited Autopoiesis rules block.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Run read-only end-to-end smoke checks against verified .autopoiesis/ modules (use standalone or with --apply).",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    args = parser.parse_args(argv)

    def _fail(code: str, message: str, rc: int = 2) -> int:
        if args.json:
            print(json.dumps({"ok": False, "error_code": code, "error": message}, indent=2))
        else:
            print(f"ERROR [{code}]: {message}", file=sys.stderr)
        return rc

    if args.apply and args.dry_run:
        return _fail("conflicting_flags", "Cannot pass both --apply and --dry-run.")

    mode = "apply" if args.apply else ("verify" if args.verify and not args.dry_run else "dry-run")
    try:
        target_root = resolve_safe_target(args.target)
        rules_paths = [resolve_safe_rules_path(target_root, rel) for rel in args.write_agent_rules]
        plan_files = collect_plan_files(args.level)
    except ValueError as exc:
        return _fail("invalid_path_or_args", str(exc))

    # Validate source files in autopoiesis repo before touching anything.
    missing_sources = [src for src, _ in plan_files if not (REPO_ROOT / src).is_file()]
    if missing_sources:
        return _fail("missing_source_files", f"Missing source files in autopoiesis repo: {missing_sources}", rc=1)

    install_dir = target_root / ".autopoiesis"
    try:
        _validate_path_chain_inside(target_root, install_dir, allow_existing_file=False)
        for _src_rel, dest_rel in plan_files:
            _validate_path_chain_inside(target_root, install_dir / dest_rel)
        for meta_name in ("install-manifest.json", "README.md"):
            _validate_path_chain_inside(target_root, install_dir / meta_name)
        _validate_path_chain_inside(target_root, install_dir / "memory", allow_existing_file=False)
        install_state = inspect_existing_install(install_dir, plan_files)
    except ValueError as exc:
        return _fail("unsafe_install_path", str(exc))

    rules_block = build_agent_rules_block(args.level)
    planned_rules: list[tuple[Path, str, str, str]] = []
    for rp in rules_paths:
        rel_str = rp.relative_to(target_root).as_posix()
        existing = rp.read_text(encoding="utf-8") if rp.is_file() else ""
        try:
            updated, action = upsert_agent_rules_text(existing, rules_block)
        except ValueError as exc:
            return _fail("malformed_rules_markers", f"{rel_str}: {exc}")
        planned_rules.append((rp, rel_str, updated, action))

    planned_entries = [{"src": src, "dest": f".autopoiesis/{dest}"} for src, dest in plan_files]

    if mode == "verify":
        if not install_dir.is_dir():
            return _fail("verify_requires_install", f"{install_dir} does not exist yet; run with --apply --verify.")
        verification = verify_installation(install_dir, args.level)
        result = {
            "ok": bool(verification["ok"]),
            "mode": "verify",
            "level": args.level,
            "os": platform.system(),
            "python": platform.python_version(),
            "target": str(target_root),
            "install_dir": str(install_dir),
            "verification": verification,
        }
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            status = "PASS" if result["ok"] else "FAIL"
            print(f"[VERIFY] {status} ({install_dir})")
            for chk in verification["checks"]:
                mark = "SKIP" if chk.get("skipped") else ("OK" if chk["ok"] else "FAIL")
                print(f"  [{mark}] {chk['name']}: {chk['detail']}")
        return 0 if result["ok"] else 1

    if mode == "dry-run":
        if args.verify:
            return _fail("conflicting_flags", "Cannot combine --dry-run with --verify; run --verify standalone or with --apply.")
        agent_rules_actions = [{"path": rel_str, "planned_action": action} for _, rel_str, _, action in planned_rules]
        result = {
            "ok": True,
            "mode": "dry-run",
            "level": args.level,
            "level_label": LEVEL_LABELS[args.level],
            "os": platform.system(),
            "python": platform.python_version(),
            "target": str(target_root),
            "install_dir": str(install_dir),
            "files": planned_entries,
            "collisions": install_state["collisions"],
            "agent_rules": agent_rules_actions,
            "rules_block_preview": rules_block if planned_rules else None,
            "verification": None,
            "next_step": f"Re-run with --apply --verify to install into {install_dir}",
        }
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(f"[DRY-RUN] {LEVEL_LABELS[args.level]}")
            print(f"  Target     : {target_root}")
            print(f"  Install dir: {install_dir} (0 files written)")
            for item in planned_entries:
                print(f"  + {item['dest']}")
            if install_state["collisions"]:
                print("  Collisions detected (pass --force only if you intend to overwrite):")
                for col in install_state["collisions"]:
                    print(f"    ! {col}")
            for ra in agent_rules_actions:
                print(f"  ~ {ra['path']} ({ra['planned_action']} delimited AUTOPOIESIS block)")
            print("\nRun again with --apply --verify to install.")
        return 0

    # Apply mode — all validations above have already passed BEFORE any write.
    if install_state["exists"] and not install_state["managed"] and not args.force:
        return _fail(
            "unmanaged_install_dir",
            f"{install_dir} already exists without a valid install-manifest.json. "
            "Move/back up that directory or pass --force to take ownership.",
        )
    if install_state["collisions"] and not args.force:
        return _fail(
            "local_collisions",
            "Refusing to overwrite locally modified or untracked files in .autopoiesis/: "
            + "; ".join(install_state["collisions"])
            + ". Back them up or pass --force.",
        )

    copied_records: list[dict[str, Any]] = []
    (install_dir / "memory").mkdir(parents=True, exist_ok=True)
    for src_rel, dest_rel in plan_files:
        src_path = REPO_ROOT / src_rel
        dest_path = install_dir / dest_rel
        raw_bytes = src_path.read_bytes()
        _atomic_write_bytes(dest_path, raw_bytes, root=target_root)
        copied_records.append({
            "src": src_rel,
            "dest": dest_rel,
            "sha256": _sha256_file(dest_path),
            "bytes": len(raw_bytes),
        })

    manifest = {
        "schema_version": 1,
        "installed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "level": args.level,
        "level_label": LEVEL_LABELS[args.level],
        "host_os": platform.system(),
        "python": platform.python_version(),
        "files": copied_records,
        "rollback": {
            "posix": "rm -rf .autopoiesis",
            "powershell": "Remove-Item -Recurse -Force .autopoiesis",
            "note": "Back up .autopoiesis/memory/ first if needed, and remove the delimited <!-- AUTOPOIESIS:START -->..<!-- AUTOPOIESIS:END --> block from your rules file.",
        },
    }
    _atomic_write_bytes(
        install_dir / "install-manifest.json",
        (json.dumps(manifest, indent=2) + "\n").encode("utf-8"),
        root=target_root,
    )
    _atomic_write_bytes(
        install_dir / "README.md",
        build_internal_readme(args.level, copied_records).encode("utf-8"),
        root=target_root,
    )

    agent_rules_actions = []
    for rp, rel_str, updated, action in planned_rules:
        _atomic_write_bytes(rp, updated.encode("utf-8"), root=target_root)
        agent_rules_actions.append({"path": rel_str, "action": action})

    verification = verify_installation(install_dir, args.level) if args.verify else None
    ok = True if verification is None else bool(verification["ok"])
    result = {
        "ok": ok,
        "mode": "apply",
        "level": args.level,
        "level_label": LEVEL_LABELS[args.level],
        "os": platform.system(),
        "python": platform.python_version(),
        "target": str(target_root),
        "install_dir": str(install_dir),
        "files": copied_records,
        "agent_rules": agent_rules_actions,
        "verification": verification,
    }
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"[APPLIED] {LEVEL_LABELS[args.level]} -> {install_dir}")
        print(f"  Copied {len(copied_records)} files + install-manifest.json + README.md")
        for ra in agent_rules_actions:
            print(f"  Rules: {ra['path']} ({ra['action']})")
        if verification is not None:
            status = "PASS" if verification["ok"] else "FAIL"
            print(f"  Verification: {status}")
            for chk in verification["checks"]:
                mark = "SKIP" if chk.get("skipped") else ("OK" if chk["ok"] else "FAIL")
                print(f"    [{mark}] {chk['name']}: {chk['detail']}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
