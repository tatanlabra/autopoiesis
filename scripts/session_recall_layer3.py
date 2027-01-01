#!/usr/bin/env python3
"""Capa 3 unificada de memoria episodica verbatim (Claude Code + Codex CLI + Gemini/Antigravity).

Porta los patrones probados de huggingface/funes sin introducir silos ni dependencias externas:
- `elide_data_uris` + redaccion local estricta ANTES de devolver texto o truncar.
- `sessions`: lista sesiones con prompt inicial, rango de fechas y conteo de turnos.
- `scan`: busqueda literal exacta (no-regex), stitch-aware, con cuota equitativa `share_by_type`
  para que `tool_result` no ahogue decisiones en prosa, y formato `oneline` + puntero `-> get`.
- `get`: drill-down por rango `seq` con encuadre de intercambio (`exchange framing`), tope duro
  de caracteres (`max_chars`) y cursor explicito de continuacion.
- `sketch`: resumen estructural determinista SIN LLM (anclas inicio/fin + deduplicacion SimHash
  64-bit + puntuacion de transicion/distintividad en orden cronologico).

Opcionalmente delega el escaneo bruto sobre gigabytes de JSONL al acelerador Rust
(`PENTA_LAYER3_RUST_BIN`) si esta disponible y validado en Fase 3.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import redaction_primitives as em  # noqa: E402

DEFAULT_CLAUDE_ROOT = Path.home() / ".claude" / "projects"
DEFAULT_CODEX_ROOT = Path.home() / ".codex" / "sessions"
DEFAULT_GEMINI_ROOT = Path.home() / ".gemini" / "antigravity-cli" / "brain"

TAILNET_RE = re.compile(r"[A-Za-z0-9._-]+\.tail[0-9a-f]+\.ts\.net", re.I)
HOME_RE = re.compile(
    r"(?i)(?:/home/[A-Za-z0-9._-]+|/Users/[A-Za-z0-9._-]+"
    r"|[A-Za-z]:(?:\\+|/)Users(?:\\+|/)[A-Za-z0-9._-]+(?:\s+[A-Za-z0-9._-]+)*(?=(?:\\+|/))"
    r"|[A-Za-z]:(?:\\+|/)Users(?:\\+|/)[A-Za-z0-9._-]+)"
)
WORD_RE = re.compile(r"[a-zA-Z0-9_áéíóúñÁÉÍÓÚÑ]{3,}")
BLOCK_TYPES = ("text", "thinking", "tool_use", "tool_result")


def _can_byte_prefilter(needle: str) -> bool:
    """True only if needle is pure printable ASCII without JSON-escaped chars (`\"`, `\\`)."""
    raw = needle.encode("utf-8")
    return all(0x20 <= b < 0x7F and b not in (34, 92) for b in raw)


def safe_text(raw: Any, *, max_chars: int | None = None) -> str:
    """Elide base64 data URIs and redact secrets/PII/private IPs/tailnet/CLI flags integrally on full text (fail-closed)."""
    text = em.redact_strict(raw)
    text = TAILNET_RE.sub("<tailnet-host>", text)
    text = HOME_RE.sub("<home>", text)
    # Fail-closed backstop contra el escaner canonico de secretos/IPs privadas.
    from scan_secret_literals import scan_text as _scan_text  # noqa: PLC0415
    findings = _scan_text(Path("layer3.md"), text, include_private_ips=True)
    if findings:
        bad_lines: set[int] = set()
        for f in findings:
            m = re.search(r":(\d+):", str(f))
            if m:
                bad_lines.add(int(m.group(1)))
        if bad_lines:
            lines = text.splitlines()
            for ln in bad_lines:
                if 1 <= ln <= len(lines):
                    lines[ln - 1] = "[LINE_REDACTED_BY_SCANNER]"
            text = "\n".join(lines)
        else:
            text = "[CONTENT_REDACTED_BY_SCANNER]"
    if max_chars is not None and len(text) > max_chars:
        return text[: max(0, max_chars - 1)] + "…"
    return text


def _iso_from_mtime(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except OSError:
        return ""


def _date_in_range(ts: str, since: str | None, until: str | None) -> bool:
    day = (ts or "")[:10]
    if not day or len(day) < 10:
        return True
    if since and day < since[:10]:
        return False
    if until and day > until[:10]:
        return False
    return True


def _safe_walk_jsonl(root: Path, filename_exact: str | None = None) -> list[Path]:
    """Walk `root` without following symlinks and enforcing strict containment under `root`."""
    if not root.is_dir() or root.is_symlink():
        return []
    root_res = root.resolve()
    out: list[Path] = []
    for cur_dir, dirnames, filenames in os.walk(root_res, followlinks=False):
        cur_path = Path(cur_dir)
        # Prune symlinked subdirectories so os.walk never traverses outside root
        dirnames[:] = [d for d in dirnames if not (cur_path / d).is_symlink()]
        for fn in filenames:
            if filename_exact is not None:
                if fn != filename_exact:
                    continue
            elif not fn.endswith(".jsonl"):
                continue
            cand = cur_path / fn
            if cand.is_symlink():
                continue
            try:
                resolved = cand.resolve()
                if not resolved.is_relative_to(root_res) or not resolved.is_file():
                    continue
            except OSError:
                continue
            out.append(cand)
    return out


def discover_session_files(
    *,
    provider: str | None = None,
    claude_root: Path = DEFAULT_CLAUDE_ROOT,
    codex_root: Path = DEFAULT_CODEX_ROOT,
    gemini_root: Path = DEFAULT_GEMINI_ROOT,
    max_files_per_provider: int = 200,
) -> list[tuple[str, str, Path]]:
    """Return newest-first list of (provider, session_id, path)."""
    wanted = {provider.lower()} if provider else {"claude", "codex", "gemini"}
    found: list[tuple[float, str, str, Path]] = []

    if "claude" in wanted and claude_root.is_dir():
        files = _safe_walk_jsonl(claude_root)
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files[:max_files_per_provider]:
            found.append((p.stat().st_mtime, "claude", p.stem, p))

    if "codex" in wanted and codex_root.is_dir():
        files = _safe_walk_jsonl(codex_root)
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files[:max_files_per_provider]:
            found.append((p.stat().st_mtime, "codex", p.stem, p))

    if "gemini" in wanted and gemini_root.is_dir():
        files = _safe_walk_jsonl(gemini_root, filename_exact="transcript.jsonl")
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for p in files[:max_files_per_provider]:
            # .../brain/<conversation-id>/.system_generated/logs/transcript.jsonl
            sid = p.parents[2].name if len(p.parents) >= 3 else p.stem
            found.append((p.stat().st_mtime, "gemini", sid, p))

    found.sort(key=lambda x: x[0], reverse=True)
    return [(prov, sid, p) for _, prov, sid, p in found]


def _extract_content_blocks(content: Any, default_role: str) -> list[tuple[str, str, str]]:
    """Return list of (block_type, tool_name, text)."""
    out: list[tuple[str, str, str]] = []
    if isinstance(content, str):
        if content.strip():
            out.append(("text", "", content))
        return out
    if isinstance(content, list):
        for item in content:
            if isinstance(item, str) and item.strip():
                out.append(("text", "", item))
            elif isinstance(item, dict):
                itype = str(item.get("type") or "")
                if itype in ("text", "input_text", "output_text"):
                    txt = str(item.get("text") or "")
                    if txt.strip():
                        out.append(("text", "", txt))
                elif itype == "thinking":
                    txt = str(item.get("thinking") or item.get("text") or "")
                    if txt.strip():
                        out.append(("thinking", "", txt))
                elif itype in ("tool_use", "function_call"):
                    tname = str(item.get("name") or "")
                    inp = json.dumps(item.get("input") or item.get("arguments") or {}, ensure_ascii=False)
                    out.append(("tool_use", tname, f"[{tname}] {inp}"))
                elif itype in ("tool_result", "function_call_output"):
                    tname = str(item.get("name") or "")
                    c = item.get("content") or item.get("output") or ""
                    if isinstance(c, list):
                        c = "\n".join(str(x.get("text") or x) if isinstance(x, dict) else str(x) for x in c)
                    txt = str(c)
                    if txt.strip():
                        out.append(("tool_result", tname, txt))
    return out


def parse_session_turns(provider: str, session_id: str, path: Path, *, max_turns: int = 20000) -> list[dict[str, Any]]:
    """Parse a Claude, Codex, or Gemini JSONL file into normalized turns with dense `seq`."""
    turns: list[dict[str, Any]] = []
    fallback_ts = _iso_from_mtime(path)
    try:
        fh = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return turns

    with fh:
        for line in fh:
            if len(turns) >= max_turns:
                break
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue

            ts = str(obj.get("timestamp") or obj.get("ts") or obj.get("created_at") or fallback_ts)
            cwd = str(obj.get("cwd") or "")
            blocks: list[tuple[str, str, str]] = []
            role = ""

            if provider == "claude":
                otype = str(obj.get("type") or "")
                if otype not in ("user", "assistant"):
                    continue
                role = otype
                msg = obj.get("message") or {}
                blocks = _extract_content_blocks(msg.get("content") if isinstance(msg, dict) else obj.get("content"), role)

            elif provider == "codex":
                otype = str(obj.get("type") or "")
                payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
                if otype == "session_meta" and not cwd:
                    cwd = str(payload.get("cwd") or "")
                    continue
                if otype == "response_item":
                    ptype = str(payload.get("type") or "")
                    if ptype == "message":
                        role = str(payload.get("role") or "assistant")
                        blocks = _extract_content_blocks(payload.get("content"), role)
                    elif ptype == "function_call":
                        role = "assistant"
                        tname = str(payload.get("name") or "")
                        blocks = [("tool_use", tname, f"[{tname}] {payload.get('arguments') or ''}")]
                    elif ptype == "function_call_output":
                        role = "tool"
                        out_txt = str(payload.get("output") or "")
                        if out_txt.strip():
                            blocks = [("tool_result", str(payload.get("call_id") or ""), out_txt)]
                elif otype == "event_msg" and payload.get("type") in ("user_message", "agent_message"):
                    role = "user" if payload.get("type") == "user_message" else "assistant"
                    txt = str(payload.get("message") or payload.get("text") or "")
                    if txt.strip():
                        blocks = [("text", "", txt)]

            elif provider == "gemini":
                otype = str(obj.get("type") or "")
                if otype == "USER_INPUT":
                    role = "user"
                    txt = str(obj.get("text") or obj.get("content") or obj.get("message") or "")
                    if not txt and isinstance(obj.get("parts"), list):
                        txt = "\n".join(str(p.get("text") or "") for p in obj["parts"] if isinstance(p, dict))
                    if txt.strip():
                        blocks = [("text", "", txt)]
                elif otype == "PLANNER_RESPONSE":
                    role = "assistant"
                    txt = str(obj.get("response") or obj.get("text") or obj.get("content") or "")
                    if txt.strip():
                        blocks.append(("text", "", txt))
                    thought = str(obj.get("thinking") or obj.get("thought") or "")
                    if thought.strip():
                        blocks.append(("thinking", "", thought))
                elif otype in ("GENERIC", "TOOL_CALL", "TOOL_RESULT"):
                    tname = str(obj.get("tool") or obj.get("name") or "")
                    err = str(obj.get("error") or "")
                    out_txt = str(obj.get("output") or obj.get("result") or obj.get("message") or "")
                    if err:
                        role = "tool"
                        blocks.append(("tool_result", tname, f"ERROR: {err}"))
                    elif out_txt.strip() and out_txt.strip() != "DONE":
                        role = "tool"
                        blocks.append(("tool_result", tname, out_txt))

            for btype, tname, txt in blocks:
                turns.append({
                    "seq": len(turns),
                    "session_id": session_id,
                    "provider": provider,
                    "ts": ts,
                    "role": role or "assistant",
                    "block_type": btype,
                    "tool_name": tname,
                    "cwd": cwd,
                    "text": txt,
                })
    return turns


def list_sessions(
    *,
    provider: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 30,
    offset: int = 0,
    claude_root: Path = DEFAULT_CLAUDE_ROOT,
    codex_root: Path = DEFAULT_CODEX_ROOT,
    gemini_root: Path = DEFAULT_GEMINI_ROOT,
) -> dict[str, Any]:
    if limit <= 0 or limit > 200:
        raise ValueError("limit must be between 1 and 200")
    if offset < 0:
        raise ValueError("offset must be >= 0")

    files = discover_session_files(
        provider=provider,
        claude_root=claude_root,
        codex_root=codex_root,
        gemini_root=gemini_root,
        max_files_per_provider=max(limit + offset + 30, 120),
    )
    matched: list[dict[str, Any]] = []
    for prov, sid, path in files:
        ts_file = _iso_from_mtime(path)
        if not _date_in_range(ts_file, since, until):
            continue
        turns = parse_session_turns(prov, sid, path, max_turns=40)
        if not turns:
            continue
        first_ts = turns[0]["ts"] or ts_file
        if not _date_in_range(first_ts, since, until):
            continue
        opening = next((t["text"] for t in turns if t["role"] == "user" and t["block_type"] == "text"), turns[0]["text"])
        matched.append({
            "session_id": sid,
            "provider": prov,
            "started_at": first_ts,
            "updated_at": ts_file,
            "sampled_turns": len(turns),
            "bytes": path.stat().st_size,
            "opening": safe_text(opening, max_chars=140).replace("\n", " "),
            "drill_down": f"get {sid} --from 0 --to 15",
        })

    total = len(matched)
    page = matched[offset : offset + limit]
    next_offset = offset + len(page) if offset + len(page) < total else None
    return {
        "status": "ok" if page else "empty",
        "total_matched": total,
        "offset": offset,
        "limit": limit,
        "next_offset": next_offset,
        "sessions": page,
    }


def _find_session_file(
    session_id: str,
    *,
    provider: str | None = None,
    claude_root: Path = DEFAULT_CLAUDE_ROOT,
    codex_root: Path = DEFAULT_CODEX_ROOT,
    gemini_root: Path = DEFAULT_GEMINI_ROOT,
) -> tuple[str, str, Path] | None:
    files = discover_session_files(
        provider=provider,
        claude_root=claude_root,
        codex_root=codex_root,
        gemini_root=gemini_root,
        max_files_per_provider=3000,
    )
    for prov, sid, path in files:
        if sid == session_id or sid.startswith(session_id):
            return (prov, sid, path)
    return None


def _share_by_type(hits: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Ported from funes (src/commands/recall.rs): balance pool across block_types so tool_result cannot drown text."""
    if len(hits) <= limit:
        return hits
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for h in hits:
        by_type[str(h.get("block_type") or "text")].append(h)
    active_types = [bt for bt in BLOCK_TYPES if by_type.get(bt)]
    if not active_types:
        return hits[:limit]
    selected: list[dict[str, Any]] = []
    idx = {bt: 0 for bt in active_types}
    while len(selected) < limit:
        progressed = False
        for bt in active_types:
            if len(selected) >= limit:
                break
            pos = idx[bt]
            if pos < len(by_type[bt]):
                selected.append(by_type[bt][pos])
                idx[bt] = pos + 1
                progressed = True
        if not progressed:
            break
    return selected


def scan_sessions(
    needle: str,
    *,
    session_id: str | None = None,
    provider: str | None = None,
    since: str | None = None,
    until: str | None = None,
    block_type: str | None = None,
    ignore_case: bool = False,
    context_chars: int = 120,
    limit: int = 25,
    oneline: bool = False,
    max_files_per_provider: int = 80,
    claude_root: Path = DEFAULT_CLAUDE_ROOT,
    codex_root: Path = DEFAULT_CODEX_ROOT,
    gemini_root: Path = DEFAULT_GEMINI_ROOT,
) -> dict[str, Any]:
    """Literal (non-regex) search across redacted sessions with share_by_type and -> get pointers."""
    if not needle or not needle.strip():
        raise ValueError("needle must be a non-empty literal string")
    if block_type and block_type not in BLOCK_TYPES:
        raise ValueError(f"block_type must be one of {BLOCK_TYPES}")

    # Optional Rust parallel RFC 8259 JSONL turn scanner (Phase 3):
    # Rust scans & extracts matching turns across all JSONL files in parallel (mirroring
    # `parse_session_turns()` 1-to-1 for exact `seq` & nested blocks) and hands ONLY matching
    # full turns to Python, which runs full-turn integral redaction (`safe_text`) BEFORE slicing.
    backend = "python"
    rust_env = os.environ.get("PENTA_LAYER3_RUST_BIN", "").strip()
    default_rust = SCRIPT_DIR.parent / "tools" / "layer3-fastscan" / "target" / "release" / "layer3-fastscan"
    rust_bin = None if rust_env.lower() in ("0", "off", "false", "none") else (rust_env or (str(default_rust) if default_rust.is_file() else None))
    files_scanned = 0
    needle_cmp = needle.lower() if ignore_case else needle
    raw_hits: list[dict[str, Any]] = []

    if not session_id and rust_bin and Path(rust_bin).is_file():
        cmd = [
            rust_bin, "scan-turns",
            "--needle", needle,
            "--max-files", str(max_files_per_provider),
            "--max-candidates", str(max(limit * 4 + 16, 40)),
            "--claude-root", str(claude_root),
            "--codex-root", str(codex_root),
            "--gemini-root", str(gemini_root),
        ]
        if provider:
            cmd.extend(["--provider", provider])
        if block_type:
            cmd.extend(["--block-type", block_type])
        if since:
            cmd.extend(["--since", since])
        if until:
            cmd.extend(["--until", until])
        if ignore_case:
            cmd.append("--ignore-case")
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
        except (subprocess.TimeoutExpired, OSError):
            proc = None
        if proc is not None and proc.returncode == 0 and proc.stdout.strip().startswith("{"):
            fdata = json.loads(proc.stdout)
            files_scanned = int(fdata.get("files_scanned") or 0)
            backend = "rust"
            for t in fdata.get("turns") or []:
                redacted_full = safe_text(str(t.get("text") or ""))
                hay = redacted_full.lower() if ignore_case else redacted_full
                pos = hay.find(needle_cmp)
                if pos < 0:
                    continue
                lo = max(0, pos - context_chars)
                hi = min(len(redacted_full), pos + len(needle) + context_chars)
                snippet = redacted_full[lo:hi]
                seq = int(t["seq"])
                sid = str(t["session_id"])
                prov = str(t["provider"])
                f_seq = max(0, seq - 2)
                t_seq = seq + 2
                raw_hits.append({
                    "session_id": sid,
                    "provider": prov,
                    "seq": seq,
                    "from_seq": f_seq,
                    "to_seq": t_seq,
                    "ts": str(t["ts"]),
                    "role": str(t["role"]),
                    "block_type": str(t["block_type"]),
                    "tool_name": str(t["tool_name"]),
                    "snippet": snippet,
                    "drill_down": f"get {sid} --from {f_seq} --to {t_seq}",
                    "oneline": (
                        f"[{str(t['ts'])[:19]}] {prov} {sid[:8]} {t['block_type']} "
                        f"→ get {sid} --from {f_seq} --to {t_seq} · {snippet[:120].replace(chr(10), ' ')}"
                    ),
                })
                if len(raw_hits) >= limit * 4:
                    break

    if backend == "python":
        if session_id:
            found = _find_session_file(
                session_id, provider=provider, claude_root=claude_root, codex_root=codex_root, gemini_root=gemini_root
            )
            if found is None:
                return {"status": "not_found", "error": f"session not found: {session_id}", "hits": []}
            targets = [found]
        else:
            targets = discover_session_files(
                provider=provider,
                claude_root=claude_root,
                codex_root=codex_root,
                gemini_root=gemini_root,
                max_files_per_provider=max_files_per_provider,
            )

        prefilter_ok = _can_byte_prefilter(needle)
        for prov, sid, path in targets:
            if not session_id and not _date_in_range(_iso_from_mtime(path), since, until):
                continue
            try:
                blob = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            files_scanned += 1
            if prefilter_ok:
                hay_fast = blob.lower() if ignore_case else blob
                if needle_cmp not in hay_fast and "\\u" not in blob:
                    continue
            turns = parse_session_turns(prov, sid, path)
            for t in turns:
                if block_type and t["block_type"] != block_type:
                    continue
                if not _date_in_range(t["ts"], since, until):
                    continue
                raw_hay = t["text"].lower() if ignore_case else t["text"]
                if needle_cmp not in raw_hay:
                    continue
                redacted_full = safe_text(t["text"])
                hay = redacted_full.lower() if ignore_case else redacted_full
                pos = hay.find(needle_cmp)
                if pos < 0:
                    continue
                lo = max(0, pos - context_chars)
                hi = min(len(redacted_full), pos + len(needle) + context_chars)
                snippet = redacted_full[lo:hi]
                f_seq = max(0, t["seq"] - 2)
                t_seq = t["seq"] + 2
                hit = {
                    "session_id": sid,
                    "provider": prov,
                    "seq": t["seq"],
                    "from_seq": f_seq,
                    "to_seq": t_seq,
                    "ts": t["ts"],
                    "role": t["role"],
                    "block_type": t["block_type"],
                    "tool_name": t["tool_name"],
                    "snippet": snippet,
                    "drill_down": f"get {sid} --from {f_seq} --to {t_seq}",
                    "oneline": (
                        f"[{t['ts'][:19]}] {prov} {sid[:8]} {t['block_type']} "
                        f"→ get {sid} --from {f_seq} --to {t_seq} · {snippet[:120].replace(chr(10), ' ')}"
                    ),
                }
                raw_hits.append(hit)
                if len(raw_hits) >= limit * 4:
                    break
            if len(raw_hits) >= limit * 4:
                break

    balanced = raw_hits[:limit] if (block_type or session_id) else _share_by_type(raw_hits, limit)
    out: dict[str, Any] = {
        "status": "ok" if balanced else "no_matches",
        "backend": backend,
        "needle": safe_text(needle),
        "files_scanned": files_scanned,
        "total_candidates": len(raw_hits),
        "hits": balanced,
    }
    if not balanced:
        out["hint"] = (
            "Sin coincidencias literales exactas. Prueba --ignore-case, un token mas corto "
            "(sin regex), o amplia --since / --max-files."
        )
    if oneline:
        out["lines"] = [h["oneline"] for h in balanced]
    return out


def get_session_turns(
    session_id: str,
    *,
    from_seq: int = 0,
    to_seq: int | None = None,
    max_chars: int = 24000,
    char_offset: int = 0,
    provider: str | None = None,
    claude_root: Path = DEFAULT_CLAUDE_ROOT,
    codex_root: Path = DEFAULT_CODEX_ROOT,
    gemini_root: Path = DEFAULT_GEMINI_ROOT,
) -> dict[str, Any]:
    """Read a verbatim, redacted range of turns with exchange framing and offset-aware continuation cursor."""
    if from_seq < 0:
        raise ValueError("from_seq must be >= 0")
    if char_offset < 0:
        raise ValueError("char_offset must be >= 0")
    max_chars = max(500, min(max_chars, 40000))
    found = _find_session_file(
        session_id, provider=provider, claude_root=claude_root, codex_root=codex_root, gemini_root=gemini_root
    )
    if found is None:
        return {"status": "not_found", "error": f"session not found: {session_id}", "turns": []}
    prov, sid, path = found
    turns = parse_session_turns(prov, sid, path)
    total = len(turns)
    end = min(total - 1, to_seq if to_seq is not None else from_seq + 19)
    if from_seq >= total or end < from_seq:
        return {"status": "out_of_range", "session_id": sid, "provider": prov, "total_turns": total, "turns": []}

    # Exchange framing (funes): attach the opening user prompt of this exchange if before from_seq
    opening_user = None
    for idx in range(from_seq - 1, -1, -1):
        if turns[idx]["role"] == "user" and turns[idx]["block_type"] == "text":
            opening_user = {
                "seq": turns[idx]["seq"],
                "ts": turns[idx]["ts"],
                "role": "user",
                "block_type": "text",
                "text": safe_text(turns[idx]["text"], max_chars=800),
            }
            break

    rendered: list[dict[str, Any]] = []
    used_chars = 0
    next_from: int | None = None
    next_char_offset: int | None = None
    turn_cap = min(8000, max_chars)
    for t in turns[from_seq : end + 1]:
        full_clean = safe_text(t["text"])
        start_off = char_offset if t["seq"] == from_seq else 0
        if start_off >= len(full_clean) and start_off > 0:
            continue
        rem = max_chars - used_chars
        if rendered and rem < min(len(full_clean) - start_off, turn_cap):
            next_from = t["seq"]
            next_char_offset = 0
            break
        slice_cap = min(turn_cap, rem) if rendered else turn_cap
        chunk = full_clean[start_off : start_off + slice_cap]
        truncated = (start_off + len(chunk)) < len(full_clean)
        used_chars += len(chunk)
        item: dict[str, Any] = {
            "seq": t["seq"],
            "ts": t["ts"],
            "role": t["role"],
            "block_type": t["block_type"],
            "tool_name": t["tool_name"],
            "text": chunk,
        }
        if start_off > 0 or truncated:
            item["char_offset"] = start_off
            item["total_chars"] = len(full_clean)
            item["truncated"] = truncated
        rendered.append(item)
        if truncated:
            next_from = t["seq"]
            next_char_offset = start_off + len(chunk)
            break

    return {
        "status": "ok",
        "session_id": sid,
        "provider": prov,
        "total_turns": total,
        "range": [rendered[0]["seq"], rendered[-1]["seq"]] if rendered else [from_seq, end],
        "rendered_chars": used_chars,
        "next_from": next_from,
        "next_char_offset": next_char_offset,
        "exchange_opening_user": opening_user,
        "turns": rendered,
    }


def _simhash64(text: str) -> int:
    """Deterministic 64-bit SimHash over word tokens for near-duplicate collapse without LLM."""
    weights = [0] * 64
    tokens = WORD_RE.findall(text.lower())
    if not tokens:
        return 0
    for tok, cnt in Counter(tokens).items():
        h = int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest(), "little")
        for bit in range(64):
            weights[bit] += cnt if ((h >> bit) & 1) else -cnt
    out = 0
    for bit in range(64):
        if weights[bit] > 0:
            out |= 1 << bit
    return out


def _hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def sketch_session(
    session_id: str,
    *,
    units: int = 8,
    max_chars: int = 8000,
    from_seq: int | None = None,
    to_seq: int | None = None,
    provider: str | None = None,
    claude_root: Path = DEFAULT_CLAUDE_ROOT,
    codex_root: Path = DEFAULT_CODEX_ROOT,
    gemini_root: Path = DEFAULT_GEMINI_ROOT,
) -> dict[str, Any]:
    """Deterministic LLM-free session digest (inspired by funes sketch: anchors + SimHash dedup + novelty)."""
    units = max(1, min(units, 40))
    max_chars = max(800, min(max_chars, 40000))
    found = _find_session_file(
        session_id, provider=provider, claude_root=claude_root, codex_root=codex_root, gemini_root=gemini_root
    )
    if found is None:
        return {"status": "not_found", "error": f"session not found: {session_id}", "places": []}
    prov, sid, path = found
    all_turns = parse_session_turns(prov, sid, path)
    lo = from_seq if from_seq is not None else 0
    hi = to_seq if to_seq is not None else (len(all_turns) - 1)
    eligible = [
        t for t in all_turns
        if lo <= t["seq"] <= hi and t["block_type"] != "thinking" and len(t["text"].strip()) >= 20
    ]
    if not eligible:
        return {"status": "empty", "session_id": sid, "provider": prov, "places": []}

    # Near-duplicate collapse via SimHash (Hamming <= 6)
    deduped: list[dict[str, Any]] = []
    seen_hashes: list[int] = []
    near_dups = 0
    for t in eligible:
        sh = _simhash64(t["text"])
        if any(_hamming(sh, prev) <= 6 for prev in seen_hashes[-64:]):
            near_dups += 1
            continue
        seen_hashes.append(sh)
        deduped.append({**t, "_simhash": sh, "_tokens": set(WORD_RE.findall(t["text"].lower()))})

    # IDF distinctiveness + topic transition score
    df: Counter[str] = Counter()
    for t in deduped:
        for tok in t["_tokens"]:
            df[tok] += 1
    n_docs = max(len(deduped), 1)
    scored: list[tuple[float, int, str]] = []
    for i, t in enumerate(deduped):
        toks = t["_tokens"]
        if not toks:
            continue
        idf_sum = sum(math.log((n_docs + 1) / (df[tok] + 1)) + 1.0 for tok in toks) / max(len(toks) ** 0.5, 1.0)
        prose_bonus = 1.35 if t["block_type"] == "text" else 0.75
        transition = 0.0
        if i > 0:
            prev_toks = deduped[i - 1]["_tokens"]
            union = len(toks | prev_toks)
            transition = 1.0 - (len(toks & prev_toks) / union) if union else 0.0
        scored.append((idf_sum * prose_bonus + transition * 2.0, i, "distinctive"))

    chosen_idx: dict[int, list[str]] = {}
    # Mandatory anchors: first user/text ask and last closing turn
    first_anchor = next((i for i, t in enumerate(deduped) if t["role"] == "user" and t["block_type"] == "text"), 0)
    last_anchor = len(deduped) - 1
    chosen_idx.setdefault(first_anchor, []).append("opening_anchor")
    chosen_idx.setdefault(last_anchor, []).append("closing_anchor")

    for _, idx, reason in sorted(scored, key=lambda x: x[0], reverse=True):
        if len(chosen_idx) >= units:
            break
        if idx not in chosen_idx:
            chosen_idx[idx] = [reason]

    per_unit_cap = max(240, max_chars // max(len(chosen_idx), 1))
    places: list[dict[str, Any]] = []
    rendered_chars = 0
    for idx in sorted(chosen_idx):
        t = deduped[idx]
        txt = safe_text(t["text"], max_chars=per_unit_cap)
        if places and rendered_chars + len(txt) > max_chars:
            break
        rendered_chars += len(txt)
        places.append({
            "seq": t["seq"],
            "ts": t["ts"],
            "role": t["role"],
            "block_type": t["block_type"],
            "reasons": chosen_idx[idx],
            "drill_down": f"get {sid} --from {max(0, t['seq'] - 2)} --to {t['seq'] + 2}",
            "text": txt,
        })

    return {
        "status": "ok",
        "session_id": sid,
        "provider": prov,
        "eligible_units": len(eligible),
        "near_duplicates_collapsed": near_dups,
        "rendered_chars": rendered_chars,
        "note": "Un sketch muestrea pasajes distintivos (no prueba ausencia; usar scan literal para verificar ausencia).",
        "places": places,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def _add_root_flags(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--claude-root", type=Path, default=DEFAULT_CLAUDE_ROOT)
        sp.add_argument("--codex-root", type=Path, default=DEFAULT_CODEX_ROOT)
        sp.add_argument("--gemini-root", type=Path, default=DEFAULT_GEMINI_ROOT)

    ls = sub.add_parser("sessions")
    ls.add_argument("--provider", choices=["claude", "codex", "gemini"])
    ls.add_argument("--since")
    ls.add_argument("--until")
    ls.add_argument("--limit", type=int, default=30)
    ls.add_argument("--offset", type=int, default=0)
    _add_root_flags(ls)

    sc = sub.add_parser("scan")
    sc.add_argument("needle")
    sc.add_argument("--session-id")
    sc.add_argument("--provider", choices=["claude", "codex", "gemini"])
    sc.add_argument("--since")
    sc.add_argument("--until")
    sc.add_argument("--block-type", choices=list(BLOCK_TYPES))
    sc.add_argument("-i", "--ignore-case", action="store_true")
    sc.add_argument("--context", type=int, default=120)
    sc.add_argument("--limit", type=int, default=25)
    sc.add_argument("--oneline", action="store_true")
    sc.add_argument("--max-files", type=int, default=80)
    _add_root_flags(sc)

    gt = sub.add_parser("get")
    gt.add_argument("session_id")
    gt.add_argument("--from", dest="from_seq", type=int, default=0)
    gt.add_argument("--to", dest="to_seq", type=int)
    gt.add_argument("--max-chars", type=int, default=24000)
    gt.add_argument("--char-offset", type=int, default=0)
    gt.add_argument("--provider", choices=["claude", "codex", "gemini"])
    _add_root_flags(gt)

    sk = sub.add_parser("sketch")
    sk.add_argument("session_id")
    sk.add_argument("--units", type=int, default=8)
    sk.add_argument("--max-chars", type=int, default=8000)
    sk.add_argument("--from", dest="from_seq", type=int)
    sk.add_argument("--to", dest="to_seq", type=int)
    sk.add_argument("--provider", choices=["claude", "codex", "gemini"])
    _add_root_flags(sk)

    args = p.parse_args(argv)
    roots = {
        "claude_root": args.claude_root,
        "codex_root": args.codex_root,
        "gemini_root": args.gemini_root,
    }
    if args.cmd == "sessions":
        res = list_sessions(provider=args.provider, since=args.since, until=args.until, limit=args.limit, offset=args.offset, **roots)
    elif args.cmd == "scan":
        res = scan_sessions(
            args.needle,
            session_id=args.session_id,
            provider=args.provider,
            since=args.since,
            until=args.until,
            block_type=args.block_type,
            ignore_case=args.ignore_case,
            context_chars=args.context,
            limit=args.limit,
            oneline=args.oneline,
            max_files_per_provider=args.max_files,
            **roots,
        )
    elif args.cmd == "get":
        res = get_session_turns(
            args.session_id,
            from_seq=args.from_seq,
            to_seq=args.to_seq,
            max_chars=args.max_chars,
            char_offset=args.char_offset,
            provider=args.provider,
            **roots,
        )
    else:
        res = sketch_session(
            args.session_id,
            units=args.units,
            max_chars=args.max_chars,
            from_seq=args.from_seq,
            to_seq=args.to_seq,
            provider=args.provider,
            **roots,
        )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
