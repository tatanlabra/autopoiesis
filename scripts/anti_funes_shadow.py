#!/usr/bin/env python3
"""anti_funes_shadow.py — Carril Ola 3B en modo sombra (0-cuota, sin tocar experience_memory.py).

Implementa de forma desacoplada y verificable la especificación `s14-postfreeze-eigenlessons-spec.md`:
  1. Compuerta determinista 4-señales A-MAC (T, N, C, R; 0-LLM; < 65 ms/candidato).
  2. Almacén SQLite bi-temporal sin DELETE físico (t_valid, t_invalid, t_created, t_expired).
  3. Promoción estricta de eigen-lecciones (Von Foerster: >= 2 sesiones o 1 post-mortem con gate + discard_condition).
  4. Generador de bloque retentivo-protentivo <= 2.048 bytes conservando ramas falsadas [-].
  5. Subcomando `shadow-diff` en solo lectura contra `memory/experience-events.jsonl` (S14).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
import sys
import time
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SHADOW_DB = ROOT / "memory" / "shadow" / "anti_funes_bitemporal.sqlite"
DEFAULT_EVENTS_LOG = ROOT / "memory" / "experience-events.jsonl"

TYPE_PRIORS: dict[str, float] = {
    "invariant": 1.00,
    "post_mortem": 0.95,
    "decision": 0.90,
    "falsified_branch": 0.90,
    "lesson": 0.85,
    "context": 0.70,
    "preference": 0.55,
    "transient_note": 0.15,
}
STOPWORDS = frozenset({
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "en", "y", "o",
    "a", "ante", "con", "por", "para", "que", "se", "su", "sus", "es", "son", "fue", "como",
    "cual", "cuando", "donde", "cuantas", "cuantos", "si", "no", "al", "lo", "mas", "sin",
    "hoy", "actual", "actualmente", "segun", "sobre", "entre", "esta", "este", "estos", "estas",
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "were", "has", "have", "of",
})
TOKEN_RE = re.compile(r"[a-z0-9]{2,}")
DUPLICATE_SIM_THRESHOLD = 0.85
AMAC_ADMIT_THRESHOLD = 0.55
HARD_MAX_RETENTIVE_BYTES = 2048

NEGATED_ENTITY_RE = re.compile(
    r"\b(?:no|sin|nunca)\s+(?:esta|hay|se|tiene|usa|participa|es|fue|existen|son|fueron)?\s*([a-z0-9_-]{3,})",
    re.IGNORECASE,
)
NEGATION_UNAVAILABLE_TOKENS = frozenset({
    "pendiente", "congelado", "descartados", "inaccesible", "accesible",
})
UNAVAILABLE_PHRASE_RE = re.compile(
    r"\bno\s+(?:esta|estan|hay|se|fue|fueron|existe|existen)\b[^.]{0,80}\b(?:todavia|aun|comprado|indexado|disponible|implementado)\b",
    re.IGNORECASE,
)
QUERY_META_WORDS = frozenset({
    "pueden", "contra", "modelo", "version", "estado", "actual", "sistema", "script",
    "herramienta", "datos", "archivo", "proyecto", "workspace", "servidor", "comando",
    "formula", "regla", "criterio", "brecha", "diferencia", "condiciones", "limita",
    "limitacion", "particularidad", "caracteriza", "distingue", "advierte", "demostro",
    "recomienda", "implementa", "consulta", "ejecuta", "actualizan", "almacena", "existen",
    "accede", "riesgo", "corrupcion", "exige", "cuando", "cuanto", "cuantos", "donde",
    "porque", "efectivamente", "exactos", "propietario", "corporativo", "trimestral",
})
PROPER_ENTITY_RE = re.compile(r"(?<!^)\b([A-ZÁÉÍÓÚÑ][A-Za-zÁÉÍÓÚÑáéíóúñ0-9]{2,})\b")


def _stem5(toks: set[str]) -> set[str]:
    return {t[:5] for t in toks if len(t) >= 2}


def _extract_query_entities(query: str) -> set[str]:
    parts = query.strip().split()
    if len(parts) <= 1:
        return set()
    tail = " ".join(parts[1:])
    ents: set[str] = set()
    for m in PROPER_ENTITY_RE.finditer(tail):
        tok = _strip_accents(m.group(1).lower())
        if len(tok) >= 3 and tok not in QUERY_META_WORDS:
            ents.add(tok[:5])
    return ents


def retrieve_ranked_facts(
    query: str,
    facts: list[dict[str, Any]],
    *,
    apply_bitemporal: bool = True,
    apply_abstention: bool = True,
    abs_threshold: float = 0.24,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Motor unificado de recuperación bi-temporal + abstención (usado en sombra y en LongMemEval-Penta).

    Ambos brazos (baseline acumulativo vs Anti-Funes) usan exactamente la misma función de
    scoring léxico por stems; la única diferencia es filtrar por vigencia bi-temporal
    (`t_invalid IS NULL AND t_expired IS NULL`) y aplicar la compuerta de abstención.
    """
    q_toks = tokenize(query)
    q_content = q_toks - QUERY_META_WORDS
    q_stems = _stem5(q_content or q_toks)
    q_entities = _extract_query_entities(query)
    by_id = {str(f.get("memory_id") or f.get("id") or ""): f for f in facts}
    pool = (
        [f for f in facts if not f.get("t_invalid") and not f.get("t_expired")]
        if apply_bitemporal
        else list(facts)
    )

    scored: list[dict[str, Any]] = []
    for idx, fact in enumerate(pool):
        fid = str(fact.get("memory_id") or fact.get("id") or "")
        f_text = f"{fact.get('title', '')} {fact.get('text', '')}".strip()
        f_toks = tokenize(f_text)
        sup_id = fact.get("supersedes_id") or fact.get("supersedes")
        search_toks = set(f_toks)
        if apply_bitemporal and sup_id and str(sup_id) in by_id:
            sup_fact = by_id[str(sup_id)]
            search_toks |= tokenize(f"{sup_fact.get('title', '')} {sup_fact.get('text', '')}")
        s_stems = _stem5(search_toks)
        inter_stems = q_stems & s_stems
        stem_cov = len(inter_stems) / len(q_stems) if q_stems else 0.0
        jacc_stem = len(inter_stems) / len(q_stems | s_stems) if (q_stems | s_stems) else 0.0
        sc = 0.75 * stem_cov + 0.25 * jacc_stem
        if not inter_stems and apply_abstention:
            continue
        scored.append({
            "memory_id": fid,
            "kind": fact.get("kind", "context"),
            "title": fact.get("title", fid),
            "text": fact.get("text", ""),
            "t_valid": fact.get("t_valid"),
            "t_invalid": fact.get("t_invalid"),
            "t_created": fact.get("t_created"),
            "t_expired": fact.get("t_expired"),
            "eigen_status": fact.get("eigen_status", "staging_only"),
            "score": round(sc, 6),
            "_stem_cov": stem_cov,
            "_inter_count": len(inter_stems),
            "_fact_toks": f_toks,
            "_fact_text": f_text,
            "_fact_stems": s_stems,
            "_has_supersedes": bool(sup_id),
            "_idx": idx,
        })

    # Orden determinista: mayor score; ante empate exacto, preserva orden de inserción histórico
    scored.sort(key=lambda item: (-item["score"], item["_idx"]))
    if not scored:
        return []

    if apply_abstention:
        q_raw_norm = _strip_accents(query.lower())
        filtered: list[dict[str, Any]] = []
        for item in scored:
            if item["score"] < abs_threshold or item["_inter_count"] < 2:
                continue
            if not item["_has_supersedes"]:
                if item["_stem_cov"] < 0.28:
                    continue
                if q_entities:
                    ent_cov = len(q_entities & item["_fact_stems"]) / len(q_entities)
                    if ent_cov < 0.6:
                        continue
                if (item["_fact_toks"] & NEGATION_UNAVAILABLE_TOKENS) and not (q_toks & NEGATION_UNAVAILABLE_TOKENS):
                    continue
                f_norm = _strip_accents(item["_fact_text"].lower())
                if UNAVAILABLE_PHRASE_RE.search(f_norm) and not re.search(r"\b(?:no|sin|nunca|por que)\b", q_raw_norm):
                    continue
                negated = _stem5({m.group(1).lower() for m in NEGATED_ENTITY_RE.finditer(f_norm)})
                if (negated & q_stems) and not re.search(r"\b(?:no|sin|nunca|por que)\b", q_raw_norm):
                    continue
            filtered.append(item)
        scored = filtered

    out: list[dict[str, Any]] = []
    for item in scored[:limit]:
        out.append({k: v for k, v in item.items() if not k.startswith("_")})
    return out


def _utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _strip_accents(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def tokenize(text: str) -> set[str]:
    clean = _strip_accents(str(text or "").lower())
    return {tok for tok in TOKEN_RE.findall(clean) if tok not in STOPWORDS and len(tok) >= 2}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def _parse_iso(ts: Any) -> datetime | None:
    if not isinstance(ts, str) or not ts.strip():
        return None
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS memories (
            version_seq INTEGER PRIMARY KEY AUTOINCREMENT,
            memory_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            text TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            source_ref TEXT NOT NULL,
            t_valid TEXT NOT NULL,
            t_invalid TEXT,
            t_created TEXT NOT NULL,
            t_expired TEXT,
            supersedes_id TEXT,
            eigen_status TEXT NOT NULL,
            discard_condition TEXT NOT NULL,
            amac_score REAL NOT NULL,
            tokens_json TEXT NOT NULL
        );
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_id_tx ON memories(memory_id, t_expired);")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_bitemp ON memories(t_valid, t_invalid, t_created, t_expired);")
    conn.commit()
    return conn


def compute_amac_score(
    cand: dict[str, Any],
    existing_token_sets: list[tuple[str, set[str]]],
    *,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    now = now_dt or datetime.now(UTC)
    kind = str(cand.get("kind") or "context").strip().lower()
    t_score = TYPE_PRIORS.get(kind, 0.45)

    text = f"{cand.get('title', '')} {cand.get('text', '')}".strip()
    toks = tokenize(text)
    supersedes_id = str(cand.get("supersedes_id") or "").strip() or None

    max_sim = 0.0
    for existing_id, ex_toks in existing_token_sets:
        if supersedes_id and existing_id == supersedes_id:
            continue
        sim = jaccard(toks, ex_toks)
        if sim > max_sim:
            max_sim = sim
    n_score = max(0.0, 1.0 - max_sim)

    source_ref = str(cand.get("source_ref") or "").strip()
    c_score = 0.0
    if source_ref and len(toks) >= 5:
        c_score = 1.0
    elif source_ref or len(toks) >= 5:
        c_score = 0.5

    t_valid_dt = _parse_iso(cand.get("t_valid")) or now
    age_days = max(0.0, (now - t_valid_dt).total_seconds() / 86400.0)
    r_score = max(0.25, math.exp(-0.01 * age_days))

    score = round(0.40 * t_score + 0.30 * n_score + 0.20 * c_score + 0.10 * r_score, 6)

    sessions = {str(s).strip() for s in (cand.get("session_ids") or []) if str(s).strip()}
    has_gate = bool(cand.get("has_falsified_gate"))
    discard_cond = str(cand.get("discard_condition") or "").strip()
    meets_recurrence = len(sessions) >= 2 or (kind in {"post_mortem", "invariant"} and has_gate)
    eigen_status = "eigen_promoted" if (meets_recurrence and bool(discard_cond)) else "staging_only"

    if not supersedes_id and max_sim >= DUPLICATE_SIM_THRESHOLD:
        decision = "REJECT"
        reason = "low_novelty_duplicate"
    elif score < AMAC_ADMIT_THRESHOLD:
        decision = "REJECT"
        reason = "below_amac_threshold"
    else:
        decision = "ADMIT"
        reason = "admitted"

    return {
        "score": score,
        "signals": {
            "T": round(t_score, 4),
            "N": round(n_score, 4),
            "C": round(c_score, 4),
            "R": round(r_score, 4),
        },
        "max_similarity": round(max_sim, 4),
        "decision": decision,
        "reason": reason,
        "eigen_status": eigen_status,
        "tokens": toks,
    }


def ingest_candidates(db_path: Path, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    conn = init_db(db_path)
    try:
        active_rows = conn.execute(
            "SELECT memory_id, tokens_json FROM memories WHERE t_invalid IS NULL AND t_expired IS NULL"
        ).fetchall()
        existing_sets: list[tuple[str, set[str]]] = [
            (r["memory_id"], set(json.loads(r["tokens_json"]))) for r in active_rows
        ]

        decisions: list[dict[str, Any]] = []
        latencies_ms: list[float] = []
        admitted = 0
        rejected = 0
        now_iso = _utc_now_iso()

        for cand in candidates:
            t0 = time.perf_counter()
            mid = str(cand.get("memory_id") or "").strip()
            if not mid:
                mid = "mem-" + hashlib.sha256(json.dumps(cand, sort_keys=True).encode()).hexdigest()[:12]
            res = compute_amac_score(cand, existing_sets)
            if res["decision"] == "ADMIT":
                t_valid = str(cand.get("t_valid") or now_iso)
                t_created = str(cand.get("t_created") or now_iso)
                supersedes_id = str(cand.get("supersedes_id") or "").strip() or None
                if supersedes_id:
                    # Invalidación verdaderamente bi-temporal (append-only):
                    # expira la versión previa en t_tx=t_created conservando su t_invalid=NULL para
                    # consultas históricas (as_of=T2, as_of_tx=T1), e inserta nueva versión con t_invalid=t_valid.
                    sup_rows = conn.execute(
                        "SELECT * FROM memories WHERE memory_id = ? AND t_invalid IS NULL AND t_expired IS NULL",
                        (supersedes_id,),
                    ).fetchall()
                    for sr in sup_rows:
                        conn.execute(
                            "UPDATE memories SET t_expired = ? WHERE version_seq = ?",
                            (t_created, sr["version_seq"]),
                        )
                        conn.execute(
                            """
                            INSERT INTO memories (
                                memory_id, kind, title, text, content_hash, source_ref,
                                t_valid, t_invalid, t_created, t_expired, supersedes_id,
                                eigen_status, discard_condition, amac_score, tokens_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)
                            """,
                            (
                                sr["memory_id"],
                                sr["kind"],
                                sr["title"],
                                sr["text"],
                                sr["content_hash"],
                                sr["source_ref"],
                                sr["t_valid"],
                                t_valid,
                                t_created,
                                sr["supersedes_id"],
                                sr["eigen_status"],
                                sr["discard_condition"],
                                sr["amac_score"],
                                sr["tokens_json"],
                            ),
                        )
                    existing_sets = [(eid, et) for eid, et in existing_sets if eid != supersedes_id]
                # Append-only ante colisión de memory_id: expira en tiempo de transacción, jamás borra ni reemplaza
                prior = conn.execute(
                    "SELECT version_seq FROM memories WHERE memory_id = ? AND t_expired IS NULL",
                    (mid,),
                ).fetchall()
                if prior:
                    conn.execute(
                        "UPDATE memories SET t_expired = ? WHERE memory_id = ? AND t_expired IS NULL",
                        (t_created, mid),
                    )
                    existing_sets = [(eid, et) for eid, et in existing_sets if eid != mid]
                content_hash = hashlib.sha256(str(cand.get("text") or "").encode("utf-8")).hexdigest()
                conn.execute(
                    """
                    INSERT INTO memories (
                        memory_id, kind, title, text, content_hash, source_ref,
                        t_valid, t_invalid, t_created, t_expired, supersedes_id,
                        eigen_status, discard_condition, amac_score, tokens_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL, ?, ?, ?, ?, ?)
                    """,
                    (
                        mid,
                        str(cand.get("kind") or "context").strip().lower(),
                        str(cand.get("title") or mid).strip(),
                        str(cand.get("text") or "").strip(),
                        content_hash,
                        str(cand.get("source_ref") or "").strip(),
                        t_valid,
                        t_created,
                        supersedes_id,
                        res["eigen_status"],
                        str(cand.get("discard_condition") or "").strip(),
                        res["score"],
                        json.dumps(sorted(res["tokens"])),
                    ),
                )
                existing_sets.append((mid, res["tokens"]))
                admitted += 1
            else:
                rejected += 1
            ms = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(ms)
            decisions.append({
                "memory_id": mid,
                "decision": res["decision"],
                "reason": res["reason"],
                "eigen_status": res["eigen_status"],
                "amac_score": res["score"],
                "signals": res["signals"],
                "latency_ms": round(ms, 3),
            })

        conn.commit()
        sorted_lat = sorted(latencies_ms)
        p95_idx = min(len(sorted_lat) - 1, int(math.ceil(0.95 * len(sorted_lat))) - 1) if sorted_lat else 0
        p95 = round(sorted_lat[p95_idx], 3) if sorted_lat else 0.0
        return {
            "db": str(db_path),
            "total": len(candidates),
            "admitted": admitted,
            "rejected": rejected,
            "p95_ms_per_candidate": p95,
            "decisions": decisions,
        }
    finally:
        conn.close()


def correct_fact_tx(
    db_path: Path,
    memory_id: str,
    new_text: str,
    *,
    new_title: str | None = None,
    t_created: str | None = None,
) -> dict[str, Any]:
    """Corrección retroactiva en tiempo de transacción: expira la versión errónea y crea nueva sin DELETE."""
    conn = init_db(db_path)
    try:
        cur = conn.execute(
            "SELECT * FROM memories WHERE memory_id = ? AND t_expired IS NULL ORDER BY version_seq DESC LIMIT 1",
            (memory_id,),
        ).fetchone()
        if cur is None:
            raise ValueError(f"memory_id activo no encontrado: {memory_id}")
        tx_now = str(t_created or _utc_now_iso())
        conn.execute(
            "UPDATE memories SET t_expired = ? WHERE version_seq = ?",
            (tx_now, cur["version_seq"]),
        )
        title = new_title if new_title is not None else cur["title"]
        toks = tokenize(f"{title} {new_text}")
        content_hash = hashlib.sha256(new_text.encode("utf-8")).hexdigest()
        conn.execute(
            """
            INSERT INTO memories (
                memory_id, kind, title, text, content_hash, source_ref,
                t_valid, t_invalid, t_created, t_expired, supersedes_id,
                eigen_status, discard_condition, amac_score, tokens_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)
            """,
            (
                cur["memory_id"],
                cur["kind"],
                title,
                new_text,
                content_hash,
                cur["source_ref"],
                cur["t_valid"],
                cur["t_invalid"],
                tx_now,
                cur["supersedes_id"],
                cur["eigen_status"],
                cur["discard_condition"],
                cur["amac_score"],
                json.dumps(sorted(toks)),
            ),
        )
        conn.commit()
        total_versions = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE memory_id = ?", (memory_id,)
        ).fetchone()[0]
        return {"memory_id": memory_id, "t_created": tx_now, "total_versions": int(total_versions)}
    finally:
        conn.close()


def query_bitemporal(
    db_path: Path,
    query: str,
    *,
    as_of: str | None = None,
    as_of_tx: str | None = None,
    limit: int = 5,
    min_score: float = 0.24,
) -> dict[str, Any]:
    conn = init_db(db_path)
    try:
        clauses: list[str] = []
        params: list[Any] = []
        if as_of:
            clauses.append("t_valid <= ? AND (t_invalid IS NULL OR t_invalid > ?)")
            params.extend([as_of, as_of])
        else:
            clauses.append("t_invalid IS NULL")
        if as_of_tx:
            clauses.append("t_created <= ? AND (t_expired IS NULL OR t_expired > ?)")
            params.extend([as_of_tx, as_of_tx])
        else:
            clauses.append("t_expired IS NULL")

        where_sql = " AND ".join(clauses)
        selected_rows = conn.execute(
            f"SELECT * FROM memories WHERE {where_sql} ORDER BY version_seq ASC",
            params,
        ).fetchall()
        # Contexto completo visible en ese instante de transacción para resolver anclas supersedes_id
        if as_of_tx:
            all_tx_rows = conn.execute(
                "SELECT * FROM memories WHERE t_created <= ? AND (t_expired IS NULL OR t_expired > ?) ORDER BY version_seq ASC",
                (as_of_tx, as_of_tx),
            ).fetchall()
        else:
            all_tx_rows = conn.execute(
                "SELECT * FROM memories WHERE t_expired IS NULL ORDER BY version_seq ASC"
            ).fetchall()

        selected_ids = {int(r["version_seq"]) for r in selected_rows}
        fact_dicts: list[dict[str, Any]] = []
        for r in all_tx_rows:
            d = dict(r)
            if int(r["version_seq"]) not in selected_ids:
                # Mantener solo como referencia para supersedes_id, marcado fuera de ventana vigente
                d["t_invalid"] = d.get("t_invalid") or "OUT_OF_WINDOW"
            else:
                d["t_invalid"] = None
                d["t_expired"] = None
            fact_dicts.append(d)

        hits = retrieve_ranked_facts(
            query,
            fact_dicts,
            apply_bitemporal=True,
            apply_abstention=True,
            abs_threshold=min_score,
            limit=limit,
        )
        return {
            "query": query,
            "as_of": as_of,
            "as_of_tx": as_of_tx,
            "abstained": len(hits) == 0,
            "hits": hits,
        }
    finally:
        conn.close()


def build_retentive_block(db_path: Path, *, max_bytes: int = HARD_MAX_RETENTIVE_BYTES) -> dict[str, Any]:
    if max_bytes <= 0 or max_bytes > HARD_MAX_RETENTIVE_BYTES:
        raise ValueError(
            f"max_bytes debe estar en [1, {HARD_MAX_RETENTIVE_BYTES}], recibido: {max_bytes}"
        )
    conn = init_db(db_path)
    try:
        rows = conn.execute(
            "SELECT memory_id, kind, title, discard_condition, t_valid FROM memories "
            "WHERE t_invalid IS NULL AND t_expired IS NULL ORDER BY t_valid DESC, memory_id ASC"
        ).fetchall()
        falsified = [r for r in rows if r["kind"] == "falsified_branch"]
        active = [r for r in rows if r["kind"] != "falsified_branch"]

        lines: list[str] = ["# Bloque Retentivo-Protentivo (Shadow <= 2 KB)"]
        used_bytes = len(("\n".join(lines) + "\n").encode("utf-8"))

        def _try_add(line: str) -> bool:
            nonlocal used_bytes
            chunk = (line + "\n").encode("utf-8")
            if used_bytes + len(chunk) > max_bytes:
                return False
            lines.append(line)
            used_bytes += len(chunk)
            return True

        if falsified:
            _try_add("## Ramas falsadas [-]")
            for r in falsified:
                _try_add(f"- [-] {r['memory_id']}: {r['title'][:90]}")

        if active:
            _try_add("## Decisiones vigentes [x]")
            for r in active:
                _try_add(f"- [x] {r['memory_id']}: {r['title'][:90]}")

        block = "\n".join(lines) + "\n"
        encoded = block.encode("utf-8")
        if len(encoded) > max_bytes:
            block = encoded[:max_bytes].decode("utf-8", errors="ignore")
        return {
            "max_bytes": max_bytes,
            "bytes_utf8": len(block.encode("utf-8")),
            "falsified_count": len(falsified),
            "active_count": len(active),
            "block": block,
        }
    finally:
        conn.close()


def shadow_diff_against_s14(events_path: Path) -> dict[str, Any]:
    """Read-only comparison of A-MAC + eigen rules against existing experience-events.jsonl."""
    if not events_path.is_file():
        return {"events_path": str(events_path), "total_scanned": 0, "error": "events_file_missing"}

    existing_sets: list[tuple[str, set[str]]] = []
    admitted = 0
    rejected_dup = 0
    rejected_score = 0
    eigen_promoted = 0
    staging_only = 0
    latencies: list[float] = []
    scanned = 0

    with events_path.open("r", encoding="utf-8", errors="ignore") as fh:
        for raw in fh:
            if not raw.strip():
                continue
            try:
                ev = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue
            ev_type = str(ev.get("event_type") or "")
            if ev_type not in {"context", "lesson"}:
                continue
            scanned += 1
            cand = {
                "memory_id": str(ev.get("context_id") or ev.get("id") or f"ev-{scanned}"),
                "kind": "lesson" if ev_type == "lesson" else "context",
                "title": str(ev.get("title") or ""),
                "text": " ".join(
                    str(ev.get(k) or "") for k in ("summary", "decision", "outcome")
                ).strip(),
                "source_ref": str(ev.get("source_document") or ""),
                "session_ids": [str(ev.get("session_id") or "")] if ev.get("session_id") else [],
                "has_falsified_gate": bool(ev.get("implementation_verification")),
                "discard_condition": str(ev.get("discard_condition") or ev.get("implementation_gap") or ""),
                "t_valid": str(ev.get("timestamp") or ev.get("source_date") or _utc_now_iso()),
            }
            t0 = time.perf_counter()
            res = compute_amac_score(cand, existing_sets)
            latencies.append((time.perf_counter() - t0) * 1000.0)
            if res["decision"] == "ADMIT":
                admitted += 1
                existing_sets.append((cand["memory_id"], res["tokens"]))
                if res["eigen_status"] == "eigen_promoted":
                    eigen_promoted += 1
                else:
                    staging_only += 1
            elif res["reason"] == "low_novelty_duplicate":
                rejected_dup += 1
            else:
                rejected_score += 1

    sorted_lat = sorted(latencies)
    p95 = round(sorted_lat[min(len(sorted_lat) - 1, int(math.ceil(0.95 * len(sorted_lat))) - 1)], 3) if sorted_lat else 0.0
    return {
        "schema_version": 1,
        "read_only": True,
        "events_path": str(events_path),
        "total_scanned": scanned,
        "amac_admitted": admitted,
        "amac_rejected_duplicate": rejected_dup,
        "amac_rejected_below_threshold": rejected_score,
        "eigen_promoted": eigen_promoted,
        "staging_only_needs_recurrence_or_discard": staging_only,
        "p95_ms_per_candidate": p95,
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Ola 3B Shadow Anti-Funes (0-cuota, sin mutar experience_memory.py)")
    sub = p.add_subparsers(dest="cmd", required=True)

    ing = sub.add_parser("ingest")
    ing.add_argument("--db", type=Path, default=DEFAULT_SHADOW_DB)
    ing.add_argument("--input", type=Path, required=True)
    ing.add_argument("--json", action="store_true", dest="json_output")

    q = sub.add_parser("query")
    q.add_argument("--db", type=Path, default=DEFAULT_SHADOW_DB)
    q.add_argument("--query", required=True)
    q.add_argument("--as-of")
    q.add_argument("--as-of-tx")
    q.add_argument("--limit", type=int, default=5)
    q.add_argument("--min-score", type=float, default=0.24)
    q.add_argument("--json", action="store_true", dest="json_output")

    corr = sub.add_parser("correct-tx")
    corr.add_argument("--db", type=Path, default=DEFAULT_SHADOW_DB)
    corr.add_argument("--memory-id", required=True)
    corr.add_argument("--text", required=True)
    corr.add_argument("--title")
    corr.add_argument("--t-created")
    corr.add_argument("--json", action="store_true", dest="json_output")

    rb = sub.add_parser("retentive-block")
    rb.add_argument("--db", type=Path, default=DEFAULT_SHADOW_DB)
    rb.add_argument("--max-bytes", type=int, default=HARD_MAX_RETENTIVE_BYTES)
    rb.add_argument("--json", action="store_true", dest="json_output")

    sd = sub.add_parser("shadow-diff")
    sd.add_argument("--events", type=Path, default=DEFAULT_EVENTS_LOG)
    sd.add_argument("--json", action="store_true", dest="json_output")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "ingest":
            cands = [json.loads(ln) for ln in args.input.read_text(encoding="utf-8").splitlines() if ln.strip()]
            out = ingest_candidates(args.db, cands)
        elif args.cmd == "query":
            out = query_bitemporal(
                args.db,
                args.query,
                as_of=args.as_of,
                as_of_tx=args.as_of_tx,
                limit=args.limit,
                min_score=args.min_score,
            )
        elif args.cmd == "correct-tx":
            out = correct_fact_tx(
                args.db,
                args.memory_id,
                args.text,
                new_title=args.title,
                t_created=args.t_created,
            )
        elif args.cmd == "retentive-block":
            out = build_retentive_block(args.db, max_bytes=args.max_bytes)
        else:
            out = shadow_diff_against_s14(args.events)
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2) if args.json_output else str(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
