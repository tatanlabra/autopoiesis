#!/usr/bin/env python3
"""closeout_tree_guard.py — Guardián 0-cuota de cierre DAG + diagrama D2/SVG.

Valida que todo árbol de ejecución o Plan Board v2 cierre exclusivamente en los
tres estados terminales tipados:
  - [x] verified_green      (exige verification.ref o receipt)
  - [-] falsified_discarded (exige reason no vacío)
  - [#] deferred_governed   (exige unblock no vacío y owner/approval_ref/blocker)

Rechaza DAG vacío, IDs duplicados, dependencias inexistentes, ciclos, cabos
abiertos y (con --strict-git) suciedad Git no permitida. Soporta rollback en
un paso vía PENTA_CLOSEOUT_GUARD=off y exporta un artefacto visual D2/SVG
accesible sin depender solo del color ni usar foreignObject.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

BYPASS_ENV = "PENTA_CLOSEOUT_GUARD"
TERMINAL_STATUSES = {
    "verified_green",
    "falsified_discarded",
    "deferred_governed",
}
STATUS_ALIASES = {
    "verified_green": "verified_green",
    "done": "verified_green",
    "[x]": "verified_green",
    "falsified_discarded": "falsified_discarded",
    "dropped": "falsified_discarded",
    "discarded": "falsified_discarded",
    "[-]": "falsified_discarded",
    "deferred_governed": "deferred_governed",
    "deferred": "deferred_governed",
    "blocked": "deferred_governed",
    "[#]": "deferred_governed",
    "active": "open",
    "pending": "open",
    "open": "open",
    "[.]": "open",
    "[ ]": "open",
    "[~]": "open",
    "[!]": "open",
}

D2_ID_SAFE = re.compile(r"[^A-Za-z0-9_]")
# Unified verification.ref contract (P2 / G4):
# - Standalone --tree requires canonical prefixed passing refs (rejects vacuous prose, #FAIL, #1, bare gate:, nonexistent files).
# - --from-plan-board adapts typed {kind, ref} pairs from plan-board v2 (preserving saved plans while rejecting failure/vacuous refs).
_CMD_PASS_RE = re.compile(r"^cmd:.+#0$")
_TEST_PASS_RE = re.compile(
    r"^test:.+#(?:0|pass|passed|ok|100%|\d+passed|(?P<num>\d+)/(?P<den>\d+))$",
    re.IGNORECASE,
)
_GATE_PASS_RE = re.compile(
    r"^gate:[A-Za-z0-9_./:@=\[\]-]+#(?:0|pass|passed|ok|0rojo)$",
    re.IGNORECASE,
)
_FILE_REF_RE = re.compile(
    r"^file:(?P<path>[^\s@#]+)(?:@(?:sha256:(?P<sha>[0-9a-fA-F]{7,64})|[A-Za-z0-9:_-]+)|#L\d+(?:-L\d+)?)?$"
)
_RECEIPT_REF_RE = re.compile(r"^receipt:[^\s]+$")
_COMMIT_REF_RE = re.compile(r"^commit:[0-9a-fA-F]{7,40}$")
_HUMAN_OBS_REF_RE = re.compile(r"^(?:human|obs):.+")
_KNOWN_PREFIX_RE = re.compile(r"^(?:cmd|test|gate|file|receipt|commit|human|obs):", re.IGNORECASE)
_EXPLICIT_FAIL_RE = re.compile(
    r"(?i)(?:"
    r"#(?:fail|failed|error)\b"
    r"|#[1-9]\d*$"
    r"|^(?:fail|failed|error)\b"
    r"|\b(?:status|result)\s*[:=]\s*(?:fail|failed|error)\b"
    r"|\b[1-9]\d*\s+(?:fail|failed|failures|fallo|fallos|error|errors|errores|pruebas?\s+fallidas?)\b"
    r"|\b(?:pytest|jest|vitest|npm\s+test|cargo\s+test|node\s+--test)\s+fail(?:ed)?\b"
    r"|^(?:exit(?:\s+code)?|returncode|rc)\s*[:=]?\s*[1-9]\d*$"
    r"|^\s*(?:no\s+aprobad[oa]|rechazad[oa]|not\s+approved|rejected)\s*$"
    r")"
)
_PROSE_NOT_PASSED_RE = re.compile(
    r"(?i)(?:"
    r"\bno\s+se\s+ejecut[oó]\b"
    r"|\bsin\s+ejecutar\b|\bsin\s+correr\b|\bnot\s+run\b"
    r"|\bsigue\s+rojo\b|\ben\s+rojo\b|\bstill\s+failing\b"
    r"|\bfall[oó]\b|\bfailed\b"
    r"|^\s*pendiente\b|\bpendiente\s*$"
    r")"
)
_NEGATIVE_CONTRAST_TOKENS = (
    "exit 0", "exit0", "verde", "restaurac", "mutante", "negativo",
    "rojo", "rojas", "rojos", "falsific", "correctly rejected", "rejected promotion",
    "canary", "canario", "defects", "0 fail", "0 fallos", "sin fallos",
    "fixture", "fixtures", "repro", "corregid", "control negativo", "pasó", "pass", "ok",
)
_BARE_EXIT_NONZERO_RE = re.compile(r"(?i)\b(?:exit(?:\s+code)?|returncode|rc)\s*[:=]?\s*[1-9]\d*\b")
_ANY_FRACTION_RE = re.compile(r"(?<![/\d])(\d+)/(\d+)(?![/\d])")
_VACUOUS_REF_RE = re.compile(
    r"(?i)^(?:confia(?:\s+en\s+mi)?|trust\s+me|creeme|listo|hecho|done|todo\s+bien|ya\s+esta|sin\s+evidencia|n/a|none|pendiente|-+)$"
)


def _verify_file_evidence(path_str: str, expected_sha: str | None, *, git_repo: Path | None) -> bool:
    raw_p = Path(path_str)
    if raw_p.is_absolute():
        if not raw_p.is_file():
            return False
        target = raw_p
    elif git_repo is not None:
        candidate = (git_repo / raw_p).resolve()
        if not candidate.is_file() or not candidate.is_relative_to(git_repo.resolve()):
            return False
        target = candidate
    else:
        # G2: Fail-closed on nonexistent relative file even when --git-repo is omitted.
        if not raw_p.is_file():
            return False
        target = raw_p
    if expected_sha:
        actual = hashlib.sha256(target.read_bytes()).hexdigest()
        return actual.startswith(expected_sha.lower())
    return True


def _is_valid_verification_ref(ref: Any, *, git_repo: Path | None = None, verif_obj: dict[str, Any] | None = None) -> bool:
    # G1 + G3: Enforce explicit structured verification fields (`outcome` / `exitCode`) jointly with `ref`
    # (passing structured fields NEVER override a failing/partial/invalid ref such as test:suite#FAIL or test:suite#1/5).
    if isinstance(verif_obj, dict):
        outcome = verif_obj.get("outcome")
        exit_code = verif_obj.get("exitCode") if "exitCode" in verif_obj else verif_obj.get("exit_code")
        if outcome is not None:
            if str(outcome).strip().lower() != "pass":
                return False
        if exit_code is not None:
            if isinstance(exit_code, bool) or int(exit_code) != 0:
                return False

    if not isinstance(ref, str):
        return False
    clean = ref.strip()
    if not clean:
        return False
    if _EXPLICIT_FAIL_RE.search(clean):
        # Allow documented negative-control contrast like "rojo 1 fail ... verde 15 passed" or "fixtures rojas exit 1"
        low_c = clean.lower()
        if not (any(tok in low_c for tok in ("verde", "passed", "pass", "0 fail", "sin fallos")) and any(tok in low_c for tok in ("rojo", "rojas", "mutante", "negativ", "falsific", "fixture"))):
            return False
    if _CMD_PASS_RE.match(clean):
        body = clean[4:-2].strip()
        return bool(body) and not _has_failure_verdict(body) and not _VACUOUS_REF_RE.match(body)
    tm = _TEST_PASS_RE.match(clean)
    if tm:
        body = clean[5:].rsplit("#", 1)[0].strip()
        if not body or _has_failure_verdict(body) or _VACUOUS_REF_RE.match(body):
            return False
        if tm.group("num") is not None:
            return int(tm.group("den")) > 0 and int(tm.group("num")) == int(tm.group("den"))
        return True
    if _GATE_PASS_RE.match(clean) or _RECEIPT_REF_RE.match(clean) or _COMMIT_REF_RE.match(clean):
        return True
    if _HUMAN_OBS_REF_RE.match(clean):
        body = clean.split(":", 1)[1].strip()
        return bool(body) and not _VACUOUS_REF_RE.match(body) and not _has_failure_verdict(body)
    fm = _FILE_REF_RE.match(clean)
    if fm:
        return _verify_file_evidence(fm.group("path"), fm.group("sha"), git_repo=git_repo)
    return False


def _has_failure_verdict(raw_ref: str) -> bool:
    """Detect failing test/command outcomes while allowing documented negative controls (G1 + G3)."""
    low = raw_ref.lower()
    has_neg_control = any(tok in low for tok in ("rojo", "rojas", "rojos", "mutante", "negativ", "falsific", "red fixture", "fixtures rojas", "control negativo", "canary", "canario", "correctly rejected", "rejected promotion", "bad ", "rechazad"))
    has_pass_contrast = any(tok in low for tok in ("exit 0", "exit0", "verde", "restaurac", "0 fail", "0 fallos", "sin fallos", "100%", "aprobado", "approve", "corregid", " pass", "#pass", "/77 pass"))

    if _EXPLICIT_FAIL_RE.search(raw_ref):
        if not (has_neg_control and (has_pass_contrast or "passed" in low or "ok" in low)):
            return True
    if _PROSE_NOT_PASSED_RE.search(raw_ref):
        if not (has_neg_control and has_pass_contrast):
            return True
    # Reject bare `bash gate.sh exit 1`, `guard.py rc=2`, `exit 1` unless documenting a negative control / contrast pair.
    if _BARE_EXIT_NONZERO_RE.search(raw_ref):
        if not (has_neg_control or has_pass_contrast):
            return True
    # Reject incomplete pass ratio like `63/65`, `63/65 passed`, `suite plan-board 63/65`
    # while allowing documented warnings (`350/354 OK (0 fail, 4 warn)`), viewports (`375/900/1200`), huge IDs (>10000), and coverage %.
    if not any(tok in low for tok in ("0 fail", "0 fallos", "sin fallos", "warn", "aviso", "pre-existing", "baseline", "cobertura", "viewport", "light/dark", "%")):
        for m in _ANY_FRACTION_RE.finditer(raw_ref):
            num, den = int(m.group(1)), int(m.group(2))
            if 0 < den <= 10000 and num < den:
                if not (has_neg_control and has_pass_contrast):
                    return True
    return False


def _adapt_plan_board_verification(verif: dict[str, Any]) -> dict[str, Any]:
    """Translate plan-board {kind, ref, outcome?, exitCode?} into the single canonical closeout_tree_guard contract (P2 + G1/G3)."""
    kind = str(verif.get("kind") or "").strip().lower()
    raw_ref = str(verif.get("ref") or "").strip()
    extra = {k: verif[k] for k in ("outcome", "exitCode", "exit_code") if k in verif}
    if not raw_ref:
        return verif
    # If structured outcome/exitCode is present, preserve it directly without rewriting ref semantics.
    if extra:
        return {"kind": kind or "test", "ref": raw_ref, **extra}
    # Already prefixed: enforce strict canonical grammar directly (never mask #FAIL or #1).
    if _KNOWN_PREFIX_RE.match(raw_ref):
        return {"kind": kind or "test", "ref": raw_ref}
    # Reject explicit failure verdicts or vacuous prose even when typed by plan-board.
    if _has_failure_verdict(raw_ref) or _VACUOUS_REF_RE.match(raw_ref):
        return {"kind": kind or "test", "ref": raw_ref}
    if kind == "test":
        return {"kind": "test", "ref": f"test:{raw_ref}#PASS"}
    if kind == "command":
        return {"kind": "command", "ref": f"cmd:{raw_ref}#0"}
    if kind == "human":
        return {"kind": "human", "ref": f"human:{raw_ref}"}
    if kind == "observation":
        return {"kind": "observation", "ref": f"obs:{raw_ref}"}
    return verif


def _is_bypassed() -> bool:
    raw = str(os.environ.get(BYPASS_ENV, "")).strip().lower()
    return raw in {"off", "0", "false", "disabled", "bypass"}


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _normalize_from_plan_board(payload: dict[str, Any]) -> dict[str, Any]:
    board = payload.get("board") if isinstance(payload.get("board"), dict) else payload
    plan_meta = board.get("plan") if isinstance(board.get("plan"), dict) else {}
    items = board.get("items")
    if not isinstance(items, list):
        raise ValueError("El archivo de Plan Board no contiene una lista 'items'")
    nodes: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_status = str(item.get("status") or "pending").strip().lower()
        blocker = item.get("blocker") if isinstance(item.get("blocker"), dict) else {}
        node: dict[str, Any] = {
            "id": str(item.get("id") or "").strip(),
            "title": str(item.get("step") or item.get("title") or item.get("id") or "").strip(),
            "status": STATUS_ALIASES.get(raw_status, "open"),
            "deps": [str(d) for d in (item.get("deps") or [])],
        }
        if isinstance(item.get("verification"), dict):
            node["verification"] = _adapt_plan_board_verification(item["verification"])
        if _nonempty(item.get("reason")):
            node["reason"] = str(item["reason"]).strip()
        if _nonempty(item.get("supersededBy")):
            node["reason"] = node.get("reason") or f"supersededBy:{item['supersededBy']}"
        if _nonempty(blocker.get("unblock")):
            node["unblock"] = str(blocker["unblock"]).strip()
            node["owner"] = str(blocker.get("kind") or "gate")
        nodes.append(node)
    return {
        "schema_version": 1,
        "title": str(plan_meta.get("title") or payload.get("planId") or "Plan Board Closeout"),
        "plan_id": str(payload.get("planId") or ""),
        "rev": payload.get("rev"),
        "nodes": nodes,
    }


def _detect_cycles(node_order: list[str], deps_map: dict[str, list[str]]) -> list[list[str]]:
    state: dict[str, int] = {}
    cycles: list[list[str]] = []

    def dfs(nid: str, trail: list[str]) -> None:
        mark = state.get(nid, 0)
        if mark == 1:
            if nid in trail:
                idx = trail.index(nid)
                cycles.append(trail[idx:] + [nid])
            else:
                cycles.append(trail + [nid])
            return
        if mark == 2:
            return
        state[nid] = 1
        for dep in deps_map.get(nid, []):
            if dep in deps_map:
                dfs(dep, trail + [nid])
        state[nid] = 2

    for nid in node_order:
        if state.get(nid, 0) == 0:
            dfs(nid, [])
    return cycles


def _git_dirty_paths(repo: Path, allow_globs: list[str]) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain=v1", "-uall"],
        text=True,
        capture_output=True,
        check=False,
        timeout=5,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git status falló en {repo}: {proc.stderr.strip()}")
    dirty: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        raw_path = line[3:].strip()
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1].strip()
        raw_path = raw_path.strip('"')
        if any(fnmatch.fnmatch(raw_path, pat) for pat in allow_globs):
            continue
        dirty.append(raw_path)
    return dirty


def validate_tree(
    tree: dict[str, Any],
    *,
    git_repo: Path | None = None,
    strict_git: bool = False,
    allow_dirty_globs: list[str] | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    issues: list[dict[str, Any]] = []
    open_cords: list[str] = []
    counts = {
        "verified_green": 0,
        "falsified_discarded": 0,
        "deferred_governed": 0,
        "open": 0,
    }

    raw_nodes = tree.get("nodes")
    if not isinstance(raw_nodes, list) or len(raw_nodes) == 0:
        issues.append({"code": "empty_dag", "node_id": None, "message": "El árbol de cierre no contiene nodos"})
        guard_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return {
            "status": "FAIL",
            "title": str(tree.get("title") or "Closeout Tree"),
            "plan_id": str(tree.get("plan_id") or ""),
            "counts": counts,
            "open_cords": open_cords,
            "issues": issues,
            "git_dirty_paths": [],
            "guard_ms": guard_ms,
            "nodes": [],
        }

    seen_ids: set[str] = set()
    node_order: list[str] = []
    deps_map: dict[str, list[str]] = {}
    normalized_nodes: list[dict[str, Any]] = []

    for idx, raw in enumerate(raw_nodes):
        if not isinstance(raw, dict):
            issues.append({"code": "invalid_node", "node_id": str(idx), "message": "Nodo no es un objeto JSON"})
            continue
        nid = str(raw.get("id") or "").strip()
        if not nid:
            issues.append({"code": "missing_id", "node_id": str(idx), "message": "Nodo sin id"})
            continue
        if nid in seen_ids:
            issues.append({"code": "duplicate_id", "node_id": nid, "message": f"ID duplicado: {nid}"})
            continue
        seen_ids.add(nid)
        node_order.append(nid)

        raw_status = str(raw.get("status") or "open").strip().lower()
        status = STATUS_ALIASES.get(raw_status, "open")
        deps = [str(d).strip() for d in (raw.get("deps") or []) if str(d).strip()]
        deps_map[nid] = deps
        title = str(raw.get("title") or nid).strip()
        node_record = {
            "id": nid,
            "title": title,
            "status": status,
            "deps": deps,
            "detail": "",
        }

        if status == "verified_green":
            verif = raw.get("verification") if isinstance(raw.get("verification"), dict) else {}
            ref = verif.get("ref") or raw.get("receipt") or raw.get("verification_ref")
            if not _nonempty(ref):
                issues.append({
                    "code": "missing_verification",
                    "node_id": nid,
                    "message": f"{nid}: estado [x] verified_green exige verification.ref o receipt",
                })
                open_cords.append(nid)
                counts["open"] += 1
                node_record["status"] = "open"
            elif not _is_valid_verification_ref(ref, git_repo=git_repo, verif_obj=verif):
                issues.append({
                    "code": "invalid_verification_ref",
                    "node_id": nid,
                    "message": (
                        f"{nid}: verification.ref '{str(ref).strip()}' no cumple gramática verificable "
                        "(cmd:<cmd>#<exit>, test:<suite>#<res>, gate:<id>[#<res>], file:<ruta>[@<sha256>], receipt:<ruta>, commit:<sha>)"
                    ),
                })
                open_cords.append(nid)
                counts["open"] += 1
                node_record["status"] = "open"
            else:
                counts["verified_green"] += 1
                node_record["detail"] = str(ref).strip()
        elif status == "falsified_discarded":
            reason = raw.get("reason") or raw.get("discard_reason")
            if not _nonempty(reason):
                issues.append({
                    "code": "missing_reason",
                    "node_id": nid,
                    "message": f"{nid}: estado [-] falsified_discarded exige reason explícito",
                })
                open_cords.append(nid)
                counts["open"] += 1
                node_record["status"] = "open"
            else:
                counts["falsified_discarded"] += 1
                node_record["detail"] = str(reason).strip()
        elif status == "deferred_governed":
            unblock = raw.get("unblock")
            owner_or_ref = raw.get("owner") or raw.get("approval_ref") or raw.get("exclusion_approval_ref")
            if not _nonempty(unblock) or not _nonempty(owner_or_ref):
                issues.append({
                    "code": "missing_unblock",
                    "node_id": nid,
                    "message": f"{nid}: estado [#] deferred_governed exige unblock y owner/approval_ref",
                })
                open_cords.append(nid)
                counts["open"] += 1
                node_record["status"] = "open"
            else:
                counts["deferred_governed"] += 1
                node_record["detail"] = f"unblock: {str(unblock).strip()}"
        else:
            issues.append({
                "code": "open_cord",
                "node_id": nid,
                "message": f"{nid}: cabo abierto en estado '{raw_status}'",
            })
            open_cords.append(nid)
            counts["open"] += 1

        normalized_nodes.append(node_record)

    status_by_id = {n["id"]: n["status"] for n in normalized_nodes}
    for nid in node_order:
        for dep in deps_map.get(nid, []):
            if dep not in seen_ids:
                issues.append({
                    "code": "unknown_dependency",
                    "node_id": nid,
                    "message": f"{nid}: dependencia inexistente '{dep}'",
                })
            elif status_by_id.get(nid) == "verified_green" and status_by_id.get(dep) != "verified_green":
                issues.append({
                    "code": "invalid_dependency_state",
                    "node_id": nid,
                    "message": (
                        f"{nid}: nodo [x] verified_green depende de '{dep}' en estado "
                        f"'{status_by_id.get(dep)}' (solo puede depender de nodos verified_green)"
                    ),
                })

    for cycle in _detect_cycles(node_order, deps_map):
        issues.append({
            "code": "cycle_detected",
            "node_id": cycle[0],
            "message": "Ciclo en DAG: " + " -> ".join(cycle),
        })

    dirty_paths: list[str] = []
    if git_repo is not None:
        try:
            dirty_paths = _git_dirty_paths(git_repo, allow_dirty_globs or [])
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            issues.append({"code": "git_error", "node_id": None, "message": str(exc)})
        if strict_git and dirty_paths:
            issues.append({
                "code": "git_dirty",
                "node_id": None,
                "message": f"{len(dirty_paths)} ruta(s) sin commitear en {git_repo}",
            })

    guard_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return {
        "status": "PASS" if not issues else "FAIL",
        "title": str(tree.get("title") or "Closeout Tree"),
        "plan_id": str(tree.get("plan_id") or ""),
        "counts": counts,
        "open_cords": open_cords,
        "issues": issues,
        "git_dirty_paths": dirty_paths,
        "guard_ms": guard_ms,
        "nodes": normalized_nodes,
    }


def _d2_id(raw_id: str) -> str:
    cleaned = D2_ID_SAFE.sub("_", raw_id)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"n_{cleaned}"
    return cleaned


def _d2_escape(text: str, max_len: int = 84) -> str:
    compact = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    if len(compact) > max_len:
        compact = compact[: max_len - 1].rstrip() + "…"
    compact = compact.replace("\\", "\\\\").replace('"', '\\"')
    return compact


def build_d2_source(report: dict[str, Any]) -> str:
    style_map = {
        "verified_green": ("[x] VERIFIED", "#e8f5e9", "#2e7d32", "#1b5e20", 0),
        "falsified_discarded": ("[-] FALSIFIED", "#f3e5f5", "#6a1b9a", "#4a148c", 4),
        "deferred_governed": ("[#] DEFERRED", "#fff8e1", "#ef6c00", "#e65100", 6),
        "open": ("[!] OPEN CORD", "#ffebee", "#c62828", "#b71c1c", 2),
    }
    title = _d2_escape(str(report.get("title") or "Closeout Tree"), max_len=110)
    counts = report.get("counts") or {}
    subtitle = (
        f"[x] {counts.get('verified_green', 0)} · "
        f"[-] {counts.get('falsified_discarded', 0)} · "
        f"[#] {counts.get('deferred_governed', 0)} · "
        f"[!] {counts.get('open', 0)}"
    )
    lines = [
        "direction: down",
        "",
        f'header: "{title}\\n{subtitle}" {{',
        "  shape: rectangle",
        '  style.fill: "#eef2f7"',
        '  style.stroke: "#334155"',
        "  style.stroke-width: 2",
        "  style.bold: true",
        "}",
        "",
    ]

    id_lookup: dict[str, str] = {}
    for node in report.get("nodes", []):
        d2_node_id = _d2_id(node["id"])
        id_lookup[node["id"]] = d2_node_id
        badge, fill, stroke, font_color, dash = style_map.get(node["status"], style_map["open"])
        label = f"{badge} | {_d2_escape(node['id'], 28)}\\n{_d2_escape(node['title'], 68)}"
        if node.get("detail"):
            label += f"\\n({_d2_escape(node['detail'], 68)})"
        lines.append(f'{d2_node_id}: "{label}" {{')
        lines.append("  shape: rectangle")
        lines.append(f'  style.fill: "{fill}"')
        lines.append(f'  style.stroke: "{stroke}"')
        lines.append(f'  style.font-color: "{font_color}"')
        lines.append("  style.stroke-width: 2")
        if dash:
            lines.append(f"  style.stroke-dash: {dash}")
        lines.append("}")

    lines.append("")
    roots = [n["id"] for n in report.get("nodes", []) if not n.get("deps")]
    for root_id in roots:
        lines.append(f"header -> {id_lookup[root_id]}")
    for node in report.get("nodes", []):
        target_id = id_lookup[node["id"]]
        for dep in node.get("deps", []):
            if dep in id_lookup:
                lines.append(f"{id_lookup[dep]} -> {target_id}")
    lines.append("")
    return "\n".join(lines)


def _find_d2_binary() -> str | None:
    found = shutil.which("d2")
    if found:
        return found
    candidate = Path.home() / ".local" / "bin" / "d2"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


def render_svg(d2_path: Path, svg_path: Path, *, title: str, desc: str) -> float:
    d2_bin = _find_d2_binary()
    if not d2_bin:
        raise RuntimeError("Binario d2 no encontrado en PATH ni en ~/.local/bin/d2")
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    proc = subprocess.run(
        [d2_bin, "--layout=dagre", "--pad=24", str(d2_path), str(svg_path)],
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    render_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    if proc.returncode != 0:
        raise RuntimeError(f"d2 falló (exit {proc.returncode}): {proc.stderr.strip()}")
    svg_text = svg_path.read_text(encoding="utf-8")
    if "foreignObject" in svg_text:
        raise RuntimeError("SVG generado contiene foreignObject prohibido")
    safe_title = html.escape(title, quote=True)
    safe_desc = html.escape(desc, quote=True)
    if 'role="img"' not in svg_text:
        svg_text = re.sub(
            r"<svg\b",
            '<svg role="img" aria-labelledby="closeout-title closeout-desc"',
            svg_text,
            count=1,
        )
    if "<title id=\"closeout-title\">" not in svg_text:
        svg_text = re.sub(
            r"(<svg\b[^>]*>)",
            rf'\1<title id="closeout-title">{safe_title}</title><desc id="closeout-desc">{safe_desc}</desc>',
            svg_text,
            count=1,
        )
    svg_path.write_text(svg_text, encoding="utf-8")
    return render_ms


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Guardián 0-cuota de cierre DAG + generador D2/SVG (penta-agent v3.3)"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--tree", type=Path, help="Archivo JSON del árbol de cierre")
    group.add_argument("--from-plan-board", type=Path, help="Archivo JSON de plan-board v2")
    parser.add_argument("--git-repo", type=Path, help="Repositorio Git para reconciliación")
    parser.add_argument("--strict-git", action="store_true", help="Falla si git status reporta suciedad")
    parser.add_argument("--allow-dirty-glob", action="append", default=[], help="Patrón permitido en --strict-git")
    parser.add_argument("--d2-out", type=Path, help="Ruta de salida para el diagrama .d2")
    parser.add_argument("--render-svg", type=Path, help="Ruta de salida para el SVG renderizado vía d2")
    parser.add_argument("--json", action="store_true", dest="json_output", help="Salida JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if _is_bypassed():
        payload = {
            "status": "BYPASSED",
            "reason": f"{BYPASS_ENV}=off",
            "open_cords": [],
            "issues": [],
            "guard_ms": 0.0,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json_output else "BYPASSED (PENTA_CLOSEOUT_GUARD=off)")
        return 0

    try:
        src_path = args.tree or args.from_plan_board
        raw_payload = json.loads(src_path.read_text(encoding="utf-8"))
        if not isinstance(raw_payload, dict):
            raise ValueError("El archivo de entrada debe ser un objeto JSON")
        tree = _normalize_from_plan_board(raw_payload) if args.from_plan_board else raw_payload
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        err = {"status": "FAIL", "issues": [{"code": "input_error", "node_id": None, "message": str(exc)}], "open_cords": [], "guard_ms": 0.0}
        print(json.dumps(err, ensure_ascii=False, indent=2) if args.json_output else f"FAIL input_error: {exc}")
        return 1

    report = validate_tree(
        tree,
        git_repo=args.git_repo,
        strict_git=args.strict_git,
        allow_dirty_globs=list(args.allow_dirty_glob or []),
    )

    render_ms: float | None = None
    d2_path = args.d2_out
    if args.render_svg and d2_path is None:
        d2_path = args.render_svg.with_suffix(".d2")

    if d2_path is not None:
        d2_path.parent.mkdir(parents=True, exist_ok=True)
        d2_path.write_text(build_d2_source(report), encoding="utf-8")
        report["d2_out"] = str(d2_path)
    if args.render_svg is not None:
        try:
            counts = report["counts"]
            desc = (
                f"Estado {report['status']}: {counts['verified_green']} verificados, "
                f"{counts['falsified_discarded']} falsados, {counts['deferred_governed']} diferidos, "
                f"{counts['open']} cabos abiertos."
            )
            render_ms = render_svg(d2_path, args.render_svg, title=report["title"], desc=desc)
            report["svg_out"] = str(args.render_svg)
        except RuntimeError as exc:
            report["status"] = "FAIL"
            report["issues"].append({"code": "render_error", "node_id": None, "message": str(exc)})
    report["render_ms"] = render_ms

    if args.json_output:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        c = report["counts"]
        print(
            f"status={report['status']} verified={c['verified_green']} "
            f"falsified={c['falsified_discarded']} deferred={c['deferred_governed']} "
            f"open={c['open']} guard_ms={report['guard_ms']}"
        )
        for issue in report["issues"]:
            print(f"  - [{issue['code']}] {issue['message']}")
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
