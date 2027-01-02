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
import gzip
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
    r"\b(?:no|sin|nunca|not|never|without)\s+(?:esta|hay|se|tiene|usa|participa|es|fue|existen|son|fueron|yet|is|are|was|were|has|have|does|do)?\s*([a-z0-9_-]{3,})",
    re.IGNORECASE,
)
NEGATION_UNAVAILABLE_TOKENS = frozenset({
    "pendiente", "congelado", "descartados", "inaccesible", "accesible",
    "pending", "frozen", "discarded", "unavailable", "unimplemented",
})
UNAVAILABLE_PHRASE_RE = re.compile(
    r"(?:\bno\s+(?:esta|estan|hay|se|fue|fueron|existe|existen)\b[^.]{0,80}\b(?:todavia|aun|comprado|indexado|disponible|implementado)\b"
    r"|\bnot\s+(?:yet\s+)?(?:available|implemented|indexed|supported|installed|enabled)\b)",
    re.IGNORECASE,
)
_QUERY_NEGATION_RE = re.compile(r"\b(?:no|sin|nunca|por que|not|never|without|why)\b")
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

    # Orden determinista: mayor score; ante empate exacto, prioriza eigen_promoted y preserva orden histórico (M2)
    scored.sort(key=lambda item: (-item["score"], 0 if item.get("eigen_status") == "eigen_promoted" else 1, item["_idx"]))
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
                if UNAVAILABLE_PHRASE_RE.search(f_norm) and not _QUERY_NEGATION_RE.search(q_raw_norm):
                    continue
                negated = _stem5({m.group(1).lower() for m in NEGATED_ENTITY_RE.finditer(f_norm)})
                if (negated & q_stems) and not _QUERY_NEGATION_RE.search(q_raw_norm):
                    continue
            filtered.append(item)
        scored = filtered

    out: list[dict[str, Any]] = []
    for item in scored[:limit]:
        out.append({k: v for k, v in item.items() if not k.startswith("_")})
    return out


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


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


def _canonical_utc_iso(ts: Any, *, default: str | None = None) -> str:
    """Normalize any ISO-8601 timestamp (including timezone offsets & subseconds) to fixed-width UTC Z (M9)."""
    if ts is None or (isinstance(ts, str) and not ts.strip()):
        return default if default is not None else _utc_now_iso()
    dt = _parse_iso(ts)
    if dt is None:
        raise ValueError(f"Invalid ISO-8601 timestamp: {ts!r}")
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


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
            tokens_json TEXT NOT NULL,
            session_ids_json TEXT NOT NULL DEFAULT '[]'
        );
        """
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
    if "session_ids_json" not in cols:
        conn.execute("ALTER TABLE memories ADD COLUMN session_ids_json TEXT NOT NULL DEFAULT '[]';")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_id_tx ON memories(memory_id, t_expired);")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_bitemp ON memories(t_valid, t_invalid, t_created, t_expired);")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS project_aliases (
            alias TEXT PRIMARY KEY,
            target TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    conn.commit()
    return conn


_GUARD_MODULES_CACHE: tuple[Any, Any] | None = None


def _load_secret_guard():
    """Lazily load sibling Brooks-layer guards (scan_secret_literals + redaction_primitives).

    Only caches when BOTH guards loaded successfully so a transient import failure can
    never permanently disable full secret scanning for the remainder of the process.
    """
    global _GUARD_MODULES_CACHE
    if _GUARD_MODULES_CACHE is not None:
        return _GUARD_MODULES_CACHE
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    scan_fn = None
    redact_fn = None
    try:
        from scan_secret_literals import scan_text  # type: ignore[import-not-found]
        scan_fn = scan_text
    except Exception:
        scan_fn = None
    try:
        from redaction_primitives import redact_strict  # type: ignore[import-not-found]
        redact_fn = redact_strict
    except Exception:
        redact_fn = None
    if scan_fn is not None and redact_fn is not None:
        _GUARD_MODULES_CACHE = (scan_fn, redact_fn)
    return scan_fn, redact_fn


_FALLBACK_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)


_POLARITY_NEG_RE = re.compile(
    r"\b(?:no|sin|nunca|jamas|prohibido|evitar|not|never|without|forbidden|cannot|cant|dont|do\s+not|"
    r"disallow(?:ed)?|desactivad[oa]s?|deshabilitad[oa]s?|inactiv[oa]s?|apagad[oa]s?|disabled|inactive|off|false)\b",
    re.IGNORECASE,
)
_NUMERIC_TOKEN_RE = re.compile(r"(?:(?<!\w)[+-])?\d+(?:[.,]\d+)?[A-Za-z%]*")
_MD_INJECT_PREFIX_RE = re.compile(r"^\s*(?:#{1,6}\s+|[-*+]\s+(?:\[[^\]]*\]\s+)?|>\s+)+")
# Strict safe memory_id contract (P7): single-line identifier without whitespace or Markdown control chars.
_VALID_MEMORY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


def _normalize_canonical_text(text: str) -> str:
    """Order-, sign-, operator-, flag-, unit-, and negation-preserving canonical text normalization (P8 + M2)."""
    clean = _strip_accents(str(text or "").lower())
    # Preserve CLI double-dash flags (--force != force), comparison/equality operators (!= vs ==, > vs <), and signed numbers (-5 vs 5).
    clean = re.sub(r"(?<!\w)--([a-z0-9][a-z0-9_-]*)", r" __flag_\1__ ", clean)
    clean = clean.replace("!=", " __op_ne__ ").replace("==", " __op_eq__ ")
    clean = clean.replace("<=", " __op_le__ ").replace(">=", " __op_ge__ ")
    clean = clean.replace("<", " __op_lt__ ").replace(">", " __op_gt__ ")
    clean = re.sub(r"(?<!\w)-(\d+(?:[.,]\d+)?)", r" __neg_\1__ ", clean)
    clean = re.sub(r"(?<!\w)\+(\d+(?:[.,]\d+)?)", r" __pos_\1__ ", clean)
    clean = re.sub(r"[^a-z0-9_]+", " ", clean)
    return re.sub(r"\s+", " ", clean).strip()


def _iter_all_string_values(obj: Any) -> list[str]:
    """Recursively collect every string/scalar stored in a candidate record for fail-closed secret scanning (M1)."""
    out: list[str] = []
    if obj is None or isinstance(obj, bool):
        return out
    if isinstance(obj, str):
        if obj.strip():
            out.append(obj)
    elif isinstance(obj, (int, float)):
        out.append(str(obj))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.strip():
                out.append(k)
                if isinstance(v, (str, int, float)) and not isinstance(v, bool) and str(v).strip():
                    out.append(f"{k}={json.dumps(str(v), ensure_ascii=False)}")
            out.extend(_iter_all_string_values(v))
    elif isinstance(obj, (list, tuple, set)):
        for item in obj:
            out.extend(_iter_all_string_values(item))
    else:
        s = str(obj)
        if s.strip():
            out.append(s)
    return out


_POLARITY_ALL_RE = re.compile(
    r"\b(?:no|sin|nunca|jamas|prohibido|evitar|not|never|without|forbidden|cannot|cant|dont|do\s+not|"
    r"disallow(?:ed)?|desactivad[oa]s?|deshabilitad[oa]s?|inactiv[oa]s?|apagad[oa]s?|disabled|inactive|off|false|"
    r"activad[oa]s?|habilitad[oa]s?|activ[oa]s?|encendid[oa]s?|enabled|on|true)\b",
    re.IGNORECASE,
)


def _subject_tokens(text: str) -> set[str]:
    """Content tokens stripped of standalone numbers and polarity markers (preserving identifiers like alfa0/modulo_01) (M3)."""
    stripped = _POLARITY_ALL_RE.sub(" ", _strip_accents(str(text or "").lower()))
    stripped = re.sub(r"(?<![a-z0-9_])[+-]?\d+(?:[.,]\d+)?(?:gb|mb|kb|ms|s|m|h|%)?(?![a-z0-9_])", " ", stripped)
    return tokenize(stripped)


def _validate_memory_id(mid: str) -> bool:
    return bool(mid) and _VALID_MEMORY_ID_RE.fullmatch(mid) is not None


def _extract_polarity(text: str) -> bool:
    """Return True if text carries explicit negation/prohibition polarity (before stopword stripping)."""
    return bool(_POLARITY_NEG_RE.search(_strip_accents(str(text or "").lower())))


def _extract_numbers(text: str) -> frozenset[str]:
    return frozenset(_NUMERIC_TOKEN_RE.findall(str(text or "")))


def _sanitize_title(raw: str) -> str:
    """Collapse newlines/tabs to single spaces and neutralize Markdown heading/list injection (M6)."""
    single = re.sub(r"[\r\n\t]+", " ", str(raw or "")).strip()
    # Neutralize any embedded markdown heading or bullet markers after collapsing lines
    single = re.sub(r"(?:^|\s)#{1,6}\s+", " ", single)
    single = re.sub(r"(?:^|\s)[-*+]\s+\[(?:x|X| |!|-)\]\s*", " ", single)
    single = _MD_INJECT_PREFIX_RE.sub("", single)
    return re.sub(r"\s{2,}", " ", single).strip()


def _scan_fields_for_secrets(*values: Any) -> list[str]:
    """Centralized fail-closed secret scanner for all memory write surfaces (title, text, metadata, aliases, correct-tx)."""
    scan_fn, _ = _load_secret_guard()
    blob = "\n".join(str(v or "") for v in values if str(v or "").strip())
    if not blob:
        return []
    if scan_fn is None:
        return ["secret_scanner_unavailable"]
    raw_hits = scan_fn(Path("memory_candidate.txt"), blob, include_private_ips=True)
    return [h.split(":", 2)[-1].strip() if ":" in h else h for h in raw_hits]


def _check_and_optionally_redact(
    title: str,
    text: str,
    *,
    extra_fields: tuple[Any, ...] = (),
    redact_and_store: bool = False,
) -> tuple[str, str, list[str], bool]:
    """Fail-closed guard for memory writes (M7). Rejects if scan_secret_literals or redactor cannot load."""
    scan_fn, redact_fn = _load_secret_guard()
    if scan_fn is None:
        return title, text, ["secret_scanner_unavailable"], False

    findings = _scan_fields_for_secrets(title, text, *extra_fields)
    if not findings:
        return title, text, [], False
    if not redact_and_store or _scan_fields_for_secrets(*extra_fields):
        return title, text, findings, False
    if redact_fn is None:
        return title, text, ["secret_redactor_unavailable"], False

    r_title = redact_fn(title)
    r_text = redact_fn(text)
    post_findings = _scan_fields_for_secrets(r_title, r_text, *extra_fields)
    return r_title, r_text, post_findings, True


def add_project_alias(db_path: Path, alias: str, target: str) -> dict[str, Any]:
    a = _strip_accents(alias.strip().lower())
    t = target.strip()
    if not a or not t:
        raise ValueError("alias and target must be non-empty")
    sec_hits = _scan_fields_for_secrets(alias, target)
    if sec_hits:
        tag = "secret_scanner_unavailable" if "secret_scanner_unavailable" in sec_hits else "secret_literal_detected"
        raise ValueError(f"{tag} in alias: {sec_hits}")
    conn = init_db(db_path)
    try:
        now = _utc_now_iso()
        conn.execute(
            "INSERT OR REPLACE INTO project_aliases (alias, target, created_at) VALUES (?, ?, ?)",
            (a, t, now),
        )
        conn.commit()
        return {"alias": a, "target": t, "created_at": now}
    finally:
        conn.close()


def list_project_aliases(db_path: Path) -> dict[str, Any]:
    conn = init_db(db_path)
    try:
        rows = conn.execute("SELECT alias, target, created_at FROM project_aliases ORDER BY alias ASC").fetchall()
        return {"db": str(db_path), "aliases": [dict(r) for r in rows]}
    finally:
        conn.close()


def find_active_conflicts(
    conn: sqlite3.Connection,
    title: str,
    text: str,
    *,
    exclude_id: str | None = None,
    min_jaccard: float = 0.30,
    limit: int = 5,
) -> list[dict[str, Any]]:
    full_cand = f"{title} {text}"
    cand_toks = tokenize(full_cand)
    cand_pol = _extract_polarity(full_cand)
    cand_nums = _extract_numbers(full_cand)
    if not cand_toks:
        return []
    rows = conn.execute(
        "SELECT memory_id, kind, title, text, t_valid, tokens_json FROM memories "
        "WHERE t_invalid IS NULL AND t_expired IS NULL"
    ).fetchall()
    hits: list[dict[str, Any]] = []
    for r in rows:
        mid = str(r["memory_id"])
        if exclude_id and mid == exclude_id:
            continue
        sim = jaccard(cand_toks, set(json.loads(r["tokens_json"])))
        if sim >= min_jaccard:
            ex_full = f"{r['title']} {r['text']}"
            pol_diff = _extract_polarity(ex_full) != cand_pol
            num_diff = _extract_numbers(ex_full) != cand_nums
            hits.append({
                "memory_id": mid,
                "kind": r["kind"],
                "title": r["title"],
                "t_valid": r["t_valid"],
                "similarity": round(sim, 4),
                "polarity_conflict": pol_diff,
                "numeric_conflict": num_diff,
            })
    hits.sort(key=lambda x: (x["polarity_conflict"] or x["numeric_conflict"], x["similarity"]), reverse=True)
    return hits[:limit]


_STRUCTURED_SOURCE_REF_RE = re.compile(r"^[A-Za-z0-9_./~-]+[:#/.][A-Za-z0-9_./:@=#-]+$")


def _parse_session_ids(raw: Any) -> set[str]:
    """Return distinct non-empty session IDs from a list/tuple/set only (never iterate characters of a str)."""
    if not isinstance(raw, (list, tuple, set)):
        return set()
    return {s.strip() for s in raw if isinstance(s, str) and s.strip()}


class AmacInvertedIndex:
    """Exact inverted token index for compute_amac_score (D1).

    Precomputes tokens and subject tokens ONCE per stored memory and evaluates
    only memories sharing >= 1 token with the candidate in ascending insertion
    order, preserving bit-for-bit identical tie-breaking and decisions.
    """

    def __init__(self) -> None:
        self._entries: list[tuple[str, frozenset[str], str, frozenset[str]]] = []
        self._removed: set[int] = set()
        self._by_id: dict[str, list[int]] = {}
        self._tok_postings: dict[str, list[int]] = {}
        self._subj_postings: dict[str, list[int]] = {}

    def add(
        self,
        memory_id: str,
        tokens: set[str] | frozenset[str],
        norm_text: str,
        subject_tokens: set[str] | frozenset[str] | None = None,
    ) -> None:
        toks_f = frozenset(tokens)
        subj_f = frozenset(subject_tokens) if subject_tokens is not None else frozenset(_subject_tokens(norm_text))
        idx = len(self._entries)
        self._entries.append((memory_id, toks_f, norm_text, subj_f))
        self._by_id.setdefault(memory_id, []).append(idx)
        for t in toks_f:
            self._tok_postings.setdefault(t, []).append(idx)
        if len(subj_f) >= 3:
            for t in subj_f:
                self._subj_postings.setdefault(t, []).append(idx)

    def remove(self, memory_id: str) -> None:
        for idx in self._by_id.pop(memory_id, ()):
            self._removed.add(idx)

    def query(
        self,
        cand_toks: set[str] | frozenset[str],
        cand_norm_text: str,
        cand_subj: set[str] | frozenset[str],
        supersedes_id: str | None = None,
    ) -> tuple[float, str | None, bool, bool]:
        max_sim = 0.0
        matched_id: str | None = None
        matched_text_diff = False
        direct_subject_conflict = False
        removed = self._removed
        entries = self._entries

        tok_overlap: dict[int, int] = {}
        len_ct = len(cand_toks)
        if len_ct:
            tp = self._tok_postings
            for t in cand_toks:
                plist = tp.get(t)
                if plist:
                    for idx in plist:
                        if idx not in removed:
                            tok_overlap[idx] = tok_overlap.get(idx, 0) + 1

        subj_overlap: dict[int, int] = {}
        len_cs = len(cand_subj)
        if len_cs >= 3:
            sp = self._subj_postings
            for t in cand_subj:
                plist = sp.get(t)
                if plist:
                    for idx in plist:
                        if idx not in removed:
                            subj_overlap[idx] = subj_overlap.get(idx, 0) + 1

        if not tok_overlap and not subj_overlap:
            return max_sim, matched_id, matched_text_diff, direct_subject_conflict

        cand_indices = sorted(set(tok_overlap) | set(subj_overlap))
        for idx in cand_indices:
            existing_id, ex_toks, ex_norm_text, ex_subj = entries[idx]
            if supersedes_id and existing_id == supersedes_id:
                continue
            inter = tok_overlap.get(idx, 0)
            sim = (inter / (len_ct + len(ex_toks) - inter)) if inter else 0.0
            if sim > max_sim:
                max_sim = sim
                matched_id = existing_id
                matched_text_diff = (ex_norm_text != cand_norm_text)
            s_inter = subj_overlap.get(idx, 0)
            if s_inter and ex_norm_text != cand_norm_text and len_cs >= 3 and len(ex_subj) >= 3:
                s_sim = s_inter / (len_cs + len(ex_subj) - s_inter)
                if s_sim >= DUPLICATE_SIM_THRESHOLD:
                    direct_subject_conflict = True
                    if matched_id is None or sim >= max_sim:
                        matched_id = existing_id

        return max_sim, matched_id, matched_text_diff, direct_subject_conflict


def compute_amac_score(
    cand: dict[str, Any],
    existing_token_sets: list[tuple[Any, ...]],
    *,
    now_dt: datetime | None = None,
    inverted_index: AmacInvertedIndex | None = None,
) -> dict[str, Any]:
    now = now_dt or datetime.now(UTC)
    kind = str(cand.get("kind") or "").strip().lower()
    raw_text = str(cand.get("text") or "").strip()
    text = f"{cand.get('title', '')} {raw_text}".strip()
    toks = tokenize(text)
    cand_norm_text = _normalize_canonical_text(raw_text or text)
    cand_pol = _extract_polarity(text)
    cand_nums = _extract_numbers(text)

    # M3: Fail-closed on unknown memory kind outside canonical TYPE_PRIORS enum.
    if kind not in TYPE_PRIORS:
        return {
            "score": 0.0,
            "signals": {"T": 0.0, "N": 0.0, "C": 0.0, "R": 0.0},
            "max_similarity": 0.0,
            "decision": "REJECT",
            "reason": "unknown_kind",
            "eigen_status": "staging_only",
            "tokens": toks,
            "polarity": cand_pol,
            "numbers": cand_nums,
            "norm_text": cand_norm_text,
        }

    t_score = TYPE_PRIORS[kind]
    supersedes_id = str(cand.get("supersedes_id") or "").strip() or None

    max_sim = 0.0
    matched_id: str | None = None
    matched_text_diff = False
    direct_subject_conflict = False
    cand_subj = _subject_tokens(cand_norm_text)
    if inverted_index is not None:
        max_sim, matched_id, matched_text_diff, direct_subject_conflict = inverted_index.query(
            toks, cand_norm_text, cand_subj, supersedes_id=supersedes_id
        )
    else:
        for entry in existing_token_sets:
            existing_id = entry[0]
            ex_toks = entry[1]
            ex_norm_text = entry[2] if len(entry) >= 3 and isinstance(entry[2], str) else None
            ex_subj_cached = entry[3] if len(entry) >= 4 and isinstance(entry[3], (set, frozenset)) else None
            if supersedes_id and existing_id == supersedes_id:
                continue
            sim = jaccard(toks, ex_toks)
            if sim > max_sim:
                max_sim = sim
                matched_id = existing_id
                if ex_norm_text is not None:
                    matched_text_diff = (ex_norm_text != cand_norm_text)
                else:
                    ex_pol = entry[2] if len(entry) >= 3 and isinstance(entry[2], bool) else None
                    ex_nums = entry[3] if len(entry) >= 4 else None
                    matched_text_diff = (
                        (ex_pol is not None and ex_pol != cand_pol)
                        or (ex_nums is not None and ex_nums != cand_nums)
                    )
            # M3 (Ronda 4): Short direct contradiction on identical subject tokens (e.g. "30 s" vs "300 s", "activado" vs "desactivado").
            if ex_norm_text is not None and ex_norm_text != cand_norm_text and len(cand_subj) >= 3:
                ex_subj = ex_subj_cached if ex_subj_cached is not None else _subject_tokens(ex_norm_text)
                if len(ex_subj) >= 3 and jaccard(cand_subj, ex_subj) >= DUPLICATE_SIM_THRESHOLD:
                    direct_subject_conflict = True
                    if matched_id is None or sim >= max_sim:
                        matched_id = existing_id
    n_score = max(0.0, 1.0 - max_sim)

    # M3: Grounding signal C checks source_excerpt corroboration when provided, plus structured source_ref.
    source_ref = str(cand.get("source_ref") or "").strip()
    source_excerpt = str(cand.get("source_excerpt") or cand.get("evidence_text") or "").strip()
    c_score = 0.0
    if source_ref and source_excerpt:
        ex_toks = tokenize(source_excerpt)
        overlap = len(toks & ex_toks) / max(1, min(len(toks), len(ex_toks))) if (toks and ex_toks) else 0.0
        if overlap >= 0.25:
            c_score = 1.0
        elif overlap > 0.0:
            c_score = 0.5
    elif source_ref and len(toks) >= 5 and _STRUCTURED_SOURCE_REF_RE.match(source_ref):
        c_score = 1.0
    elif source_ref and len(toks) >= 4:
        c_score = 0.5

    t_valid_dt = _parse_iso(cand.get("t_valid")) or now
    age_days = max(0.0, (now - t_valid_dt).total_seconds() / 86400.0)
    r_score = max(0.25, math.exp(-0.01 * age_days))

    score = round(0.40 * t_score + 0.30 * n_score + 0.20 * c_score + 0.10 * r_score, 6)

    sessions = _parse_session_ids(cand.get("session_ids"))
    has_gate = bool(cand.get("has_falsified_gate"))
    discard_cond = str(cand.get("discard_condition") or "").strip()
    meets_recurrence = len(sessions) >= 2 or (kind in {"post_mortem", "invariant"} and has_gate)
    eigen_status = "eigen_promoted" if (meets_recurrence and bool(discard_cond)) else "staging_only"

    # P8 + M3: High token overlap or identical subject with different normalized text -> conflict_requires_supersedes.
    if direct_subject_conflict:
        decision = "REJECT"
        reason = "conflict_requires_supersedes"
    elif max_sim >= DUPLICATE_SIM_THRESHOLD:
        if matched_text_diff:
            decision = "REJECT"
            reason = "conflict_requires_supersedes"
        else:
            decision = "REJECT"
            reason = "low_novelty_duplicate"
    elif len(toks) < 3 and kind != "invariant":
        decision = "REJECT"
        reason = "below_amac_threshold"
    elif score < AMAC_ADMIT_THRESHOLD:
        decision = "REJECT"
        reason = "below_amac_threshold"
    else:
        decision = "ADMIT"
        reason = "admitted"

    out = {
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
        "subject_tokens": cand_subj,
        "polarity": cand_pol,
        "numbers": cand_nums,
        "norm_text": cand_norm_text,
    }
    if matched_id and reason in {"conflict_requires_supersedes", "low_novelty_duplicate"}:
        out["matched_memory_id"] = matched_id
    return out


def _merge_duplicate_recurrence(
    conn: sqlite3.Connection,
    matched_id: str,
    cand_work: dict[str, Any],
    *,
    tx_now: str | None = None,
) -> tuple[str | None, bool]:
    """Append-only recurrence merge: expire prior tx row and insert new tx version with updated sessions/eigen_status (M2)."""
    row = conn.execute(
        "SELECT * FROM memories "
        "WHERE memory_id = ? AND t_expired IS NULL AND t_invalid IS NULL ORDER BY version_seq DESC LIMIT 1",
        (matched_id,),
    ).fetchone()
    if row is None:
        return None, False
    try:
        existing_sessions = {str(s).strip() for s in json.loads(row["session_ids_json"] or "[]") if str(s).strip()}
    except Exception:
        existing_sessions = set()
    new_sessions = _parse_session_ids(cand_work.get("session_ids"))
    merged_sessions = sorted(existing_sessions | new_sessions)
    eff_discard = str(row["discard_condition"] or "").strip() or str(cand_work.get("discard_condition") or "").strip()
    has_gate = bool(cand_work.get("has_falsified_gate"))
    meets_rec = len(merged_sessions) >= 2 or (row["kind"] in {"post_mortem", "invariant"} and has_gate)
    new_eigen = "eigen_promoted" if (meets_rec and bool(eff_discard)) else str(row["eigen_status"])
    changed = (
        set(merged_sessions) != existing_sessions
        or eff_discard != str(row["discard_condition"] or "").strip()
        or new_eigen != str(row["eigen_status"])
    )
    if changed:
        eff_tx = tx_now or _utc_now_iso()
        conn.execute(
            "UPDATE memories SET t_expired = ? WHERE version_seq = ?",
            (eff_tx, row["version_seq"]),
        )
        conn.execute(
            """
            INSERT INTO memories (
                memory_id, kind, title, text, content_hash, source_ref,
                t_valid, t_invalid, t_created, t_expired, supersedes_id,
                eigen_status, discard_condition, amac_score, tokens_json, session_ids_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["memory_id"],
                row["kind"],
                row["title"],
                row["text"],
                row["content_hash"],
                row["source_ref"],
                row["t_valid"],
                row["t_invalid"],
                eff_tx,
                row["supersedes_id"],
                new_eigen,
                eff_discard,
                row["amac_score"],
                row["tokens_json"],
                json.dumps(merged_sessions),
            ),
        )
    return new_eigen, changed


def ingest_candidates(
    db_path: Path,
    candidates: list[dict[str, Any]],
    *,
    enforce_secret_gate: bool = True,
    redact_and_store: bool = False,
    allow_custom_t_created: bool = True,
) -> dict[str, Any]:
    conn = init_db(db_path)
    try:
        active_rows = conn.execute(
            "SELECT memory_id, title, text, tokens_json FROM memories WHERE t_invalid IS NULL AND t_expired IS NULL"
        ).fetchall()
        inv_index = AmacInvertedIndex()
        for r in active_rows:
            norm_t = _normalize_canonical_text(str(r["text"] or "") or f"{r['title']} {r['text']}")
            inv_index.add(r["memory_id"], set(json.loads(r["tokens_json"])), norm_t)
        existing_sets: list[tuple[str, set[str], str]] = []

        decisions: list[dict[str, Any]] = []
        latencies_ms: list[float] = []
        admitted = 0
        rejected = 0
        rejected_secret = 0
        now_iso = _utc_now_iso()

        if enforce_secret_gate:
            # Pre-warm guard modules outside per-candidate latency loop so cold module import
            # does not skew candidate[0] p95_ms_per_candidate.
            _load_secret_guard()

        for cand in candidates:
            t0 = time.perf_counter()
            raw_mid = str(cand.get("memory_id") or "").strip()
            mid = raw_mid if raw_mid else ("mem-" + hashlib.sha256(json.dumps(cand, sort_keys=True).encode()).hexdigest()[:12])

            cand_work = dict(cand)
            # Unified write gate (P4 + P7 + M1): recursively scan EVERY persisted field in the record
            # (including session_ids, memory_id, nested metadata) BEFORE any SQLite touch.
            if enforce_secret_gate:
                non_body_fields = {k: v for k, v in cand_work.items() if k not in {"title", "text"}}
                extra_vals = tuple(_iter_all_string_values(non_body_fields))
                non_body_json = json.dumps(non_body_fields, ensure_ascii=False, sort_keys=True)
                c_title, c_text, sec_hits, was_redacted = _check_and_optionally_redact(
                    str(cand_work.get("title") or ""),
                    str(cand_work.get("text") or ""),
                    extra_fields=(raw_mid, non_body_json, *extra_vals),
                    redact_and_store=redact_and_store,
                )
                if sec_hits:
                    ms = (time.perf_counter() - t0) * 1000.0
                    latencies_ms.append(ms)
                    rejected += 1
                    rejected_secret += 1
                    decisions.append({
                        "memory_id": _sanitize_title(mid)[:64] or "rejected",
                        "decision": "REJECT",
                        "reason": (
                            "secret_scanner_unavailable"
                            if "secret_scanner_unavailable" in sec_hits or "secret_redactor_unavailable" in sec_hits
                            else "secret_literal_detected"
                        ),
                        "secret_findings": sec_hits,
                        "eigen_status": "staging_only",
                        "amac_score": 0.0,
                        "signals": {},
                        "latency_ms": round(ms, 3),
                    })
                    continue
                if was_redacted:
                    cand_work["title"] = c_title
                    cand_work["text"] = c_text

            if not _validate_memory_id(mid):
                ms = (time.perf_counter() - t0) * 1000.0
                latencies_ms.append(ms)
                rejected += 1
                decisions.append({
                    "memory_id": _sanitize_title(mid)[:64] or "invalid",
                    "decision": "REJECT",
                    "reason": "invalid_memory_id",
                    "eigen_status": "staging_only",
                    "amac_score": 0.0,
                    "signals": {},
                    "latency_ms": round(ms, 3),
                })
                continue

            # Validate kind enum BEFORE any idempotency or recurrence mutation (M3).
            cand_kind = str(cand_work.get("kind") or "").strip().lower()
            if cand_kind not in TYPE_PRIORS:
                ms = (time.perf_counter() - t0) * 1000.0
                latencies_ms.append(ms)
                rejected += 1
                decisions.append({
                    "memory_id": mid,
                    "decision": "REJECT",
                    "reason": "unknown_kind",
                    "eigen_status": "staging_only",
                    "amac_score": 0.0,
                    "signals": {"T": 0.0, "N": 0.0, "C": 0.0, "R": 0.0},
                    "latency_ms": round(ms, 3),
                })
                continue

            clean_text = str(cand_work.get("text") or "").strip()
            content_hash = hashlib.sha256(clean_text.encode("utf-8")).hexdigest()

            # M4: Idempotent ingest by (memory_id, content_hash) — never revive an already superseded/ingested fact.
            same_row = conn.execute(
                "SELECT version_seq, t_invalid, t_expired, eigen_status FROM memories "
                "WHERE memory_id = ? AND content_hash = ? ORDER BY version_seq DESC LIMIT 1",
                (mid, content_hash),
            ).fetchone()
            if same_row is not None:
                eff_eigen = str(same_row["eigen_status"])
                merged = False
                if same_row["t_invalid"] is None and same_row["t_expired"] is None:
                    upd_eigen, merged = _merge_duplicate_recurrence(conn, mid, cand_work, tx_now=now_iso)
                    if upd_eigen is not None:
                        eff_eigen = upd_eigen
                reason = "already_superseded" if same_row["t_invalid"] is not None else "idempotent_already_ingested"
                ms = (time.perf_counter() - t0) * 1000.0
                latencies_ms.append(ms)
                rejected += 1
                dec_entry: dict[str, Any] = {
                    "memory_id": mid,
                    "decision": "REJECT",
                    "reason": reason,
                    "eigen_status": eff_eigen,
                    "amac_score": 0.0,
                    "signals": {},
                    "latency_ms": round(ms, 3),
                }
                if merged:
                    dec_entry["recurrence_merged"] = True
                decisions.append(dec_entry)
                continue

            # M4 (Ronda 4): Reusing an active memory_id with DIFFERENT text without explicit --supersedes
            # must NOT silently expire the prior active fact -> fail-closed with conflict_requires_supersedes.
            supersedes_id = str(cand_work.get("supersedes_id") or "").strip() or None
            active_same_id = conn.execute(
                "SELECT version_seq, content_hash FROM memories "
                "WHERE memory_id = ? AND t_invalid IS NULL AND t_expired IS NULL LIMIT 1",
                (mid,),
            ).fetchone()
            if active_same_id is not None and supersedes_id != mid:
                ms = (time.perf_counter() - t0) * 1000.0
                latencies_ms.append(ms)
                rejected += 1
                decisions.append({
                    "memory_id": mid,
                    "decision": "REJECT",
                    "reason": "memory_id_conflict_requires_supersedes",
                    "matched_memory_id": mid,
                    "eigen_status": "staging_only",
                    "amac_score": 0.0,
                    "signals": {},
                    "latency_ms": round(ms, 3),
                })
                continue

            # M10: Validate supersedes_id points to an active (non-invalidated, non-expired) target.
            if supersedes_id:
                target_row = conn.execute(
                    "SELECT t_valid FROM memories WHERE memory_id = ? AND t_invalid IS NULL AND t_expired IS NULL LIMIT 1",
                    (supersedes_id,),
                ).fetchone()
                if target_row is None:
                    ms = (time.perf_counter() - t0) * 1000.0
                    latencies_ms.append(ms)
                    rejected += 1
                    decisions.append({
                        "memory_id": mid,
                        "decision": "REJECT",
                        "reason": "supersedes_target_not_found",
                        "missing_supersedes_id": supersedes_id,
                        "eigen_status": "staging_only",
                        "amac_score": 0.0,
                        "signals": {},
                        "latency_ms": round(ms, 3),
                    })
                    continue

            res = compute_amac_score(cand_work, existing_sets, inverted_index=inv_index)
            recurrence_merged = False
            eff_eigen_status = res["eigen_status"]
            tx_time_source = "system"
            if res["decision"] == "ADMIT":
                # M9: Canonical UTC Z timestamps for reliable lexicographical comparisons in SQLite.
                t_valid = _canonical_utc_iso(cand_work.get("t_valid"), default=now_iso)
                if allow_custom_t_created and cand_work.get("t_created"):
                    t_created = _canonical_utc_iso(cand_work.get("t_created"), default=now_iso)
                    tx_time_source = "imported"
                else:
                    t_created = now_iso
                if supersedes_id:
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
                                eigen_status, discard_condition, amac_score, tokens_json, session_ids_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)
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
                                sr["session_ids_json"],
                            ),
                        )
                    inv_index.remove(supersedes_id)
                prior = conn.execute(
                    "SELECT version_seq FROM memories WHERE memory_id = ? AND t_expired IS NULL",
                    (mid,),
                ).fetchall()
                if prior:
                    conn.execute(
                        "UPDATE memories SET t_expired = ? WHERE memory_id = ? AND t_expired IS NULL",
                        (t_created, mid),
                    )
                    inv_index.remove(mid)
                clean_title = _sanitize_title(str(cand_work.get("title") or mid)) or mid
                clean_sessions = sorted(_parse_session_ids(cand_work.get("session_ids")))
                probable_conflicts = [
                    c for c in find_active_conflicts(
                        conn,
                        clean_title,
                        clean_text,
                        exclude_id=supersedes_id or mid,
                        min_jaccard=0.25,
                    )
                    if c.get("polarity_conflict") or c.get("numeric_conflict")
                ]
                conn.execute(
                    """
                    INSERT INTO memories (
                        memory_id, kind, title, text, content_hash, source_ref,
                        t_valid, t_invalid, t_created, t_expired, supersedes_id,
                        eigen_status, discard_condition, amac_score, tokens_json, session_ids_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        mid,
                        str(cand_work.get("kind") or "context").strip().lower(),
                        clean_title,
                        clean_text,
                        content_hash,
                        str(cand_work.get("source_ref") or "").strip(),
                        t_valid,
                        t_created,
                        supersedes_id,
                        eff_eigen_status,
                        str(cand_work.get("discard_condition") or "").strip(),
                        res["score"],
                        json.dumps(sorted(res["tokens"])),
                        json.dumps(clean_sessions),
                    ),
                )
                inv_index.add(mid, res["tokens"], res["norm_text"], res.get("subject_tokens"))
                admitted += 1
            else:
                probable_conflicts = []
                # M2: On low_novelty_duplicate, accumulate session_ids and re-evaluate eigen_status.
                if res["reason"] == "low_novelty_duplicate" and res.get("matched_memory_id"):
                    upd_eigen, recurrence_merged = _merge_duplicate_recurrence(
                        conn, str(res["matched_memory_id"]), cand_work, tx_now=now_iso
                    )
                    if upd_eigen is not None:
                        eff_eigen_status = upd_eigen
                rejected += 1
            ms = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(ms)
            dec_item: dict[str, Any] = {
                "memory_id": mid,
                "decision": res["decision"],
                "reason": res["reason"],
                "eigen_status": eff_eigen_status,
                "amac_score": res["score"],
                "signals": res["signals"],
                "latency_ms": round(ms, 3),
            }
            if res["decision"] == "ADMIT":
                dec_item["tx_time_source"] = tx_time_source
                if probable_conflicts:
                    dec_item["conflicts"] = probable_conflicts
                    dec_item["conflict_warnings"] = probable_conflicts
            if recurrence_merged:
                dec_item["recurrence_merged"] = True
                dec_item["matched_memory_id"] = res.get("matched_memory_id")
            decisions.append(dec_item)

        conn.commit()
        store_rows = int(conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0])
        sorted_lat = sorted(latencies_ms)
        p95_idx = min(len(sorted_lat) - 1, int(math.ceil(0.95 * len(sorted_lat))) - 1) if sorted_lat else 0
        p95 = round(sorted_lat[p95_idx], 3) if sorted_lat else 0.0
        all_conflict_warnings = [
            {"memory_id": d["memory_id"], "conflicts": d["conflicts"]}
            for d in decisions
            if d.get("conflicts")
        ]
        out_summary: dict[str, Any] = {
            "db": str(db_path),
            "total": len(candidates),
            "admitted": admitted,
            "rejected": rejected,
            "rejected_secret": rejected_secret,
            "conflicts_warned": len(all_conflict_warnings),
            "warnings": all_conflict_warnings,
            "conflicts": all_conflict_warnings,
            "store_rows": store_rows,
            "p95_ms_per_candidate": p95,
            "decisions": decisions,
        }
        return out_summary
    finally:
        conn.close()


def add_memory_inline(
    db_path: Path,
    *,
    kind: str,
    title: str,
    text: str,
    memory_id: str = "",
    supersedes_id: str = "",
    source_ref: str = "",
    discard_condition: str = "",
    session_ids: list[str] | None = None,
    has_falsified_gate: bool = False,
    t_valid: str = "",
    check_conflicts: bool = False,
    fail_on_conflict: bool = False,
    redact_and_store: bool = False,
) -> tuple[dict[str, Any], int]:
    """Single-command inline memory write with fail-closed secret guard and optional conflict check."""
    conn = init_db(db_path)
    try:
        conflicts: list[dict[str, Any]] = []
        if check_conflicts or fail_on_conflict:
            conflicts = find_active_conflicts(
                conn,
                title,
                text,
                exclude_id=supersedes_id or None,
            )
    finally:
        conn.close()

    if fail_on_conflict and conflicts and not supersedes_id:
        return (
            {
                "status": "conflict_detected",
                "conflicts": conflicts,
                "hint": f"Re-run with --supersedes {conflicts[0]['memory_id']} if replacing this rule.",
            },
            3,
        )

    cand = {
        "memory_id": memory_id,
        "kind": kind,
        "title": title,
        "text": text,
        "supersedes_id": supersedes_id or None,
        "source_ref": source_ref,
        "discard_condition": discard_condition,
        "session_ids": session_ids or [],
        "has_falsified_gate": has_falsified_gate,
        "t_valid": t_valid or _utc_now_iso(),
    }
    res = ingest_candidates(
        db_path,
        [cand],
        enforce_secret_gate=True,
        redact_and_store=redact_and_store,
        allow_custom_t_created=False,
    )
    if conflicts:
        res["potential_conflicts"] = conflicts
        if not supersedes_id:
            res["conflict_hint"] = f"Similar active memory exists; consider --supersedes {conflicts[0]['memory_id']}."
    if res.get("rejected_secret", 0) > 0:
        res["status"] = "rejected_secret"
        return res, 2
    if res["admitted"] > 0:
        res["status"] = "admitted"
        return res, 0
    # P3: Non-zero exit on ANY non-idempotent rejection (especially conflicts), never silent exit 0.
    reason = str((res.get("decisions") or [{}])[0].get("reason") or "rejected")
    if reason in {"idempotent_already_ingested", "low_novelty_duplicate"}:
        res["status"] = reason
        return res, 0
    if reason in {"conflict_requires_supersedes", "memory_id_conflict_requires_supersedes"}:
        res["status"] = reason
        return res, 3
    res["status"] = f"rejected:{reason}"
    return res, 1


def correct_fact_tx(
    db_path: Path,
    memory_id: str,
    new_text: str,
    *,
    new_title: str | None = None,
    t_created: str | None = None,
) -> dict[str, Any]:
    """Corrección retroactiva en tiempo de transacción: expira la versión errónea y crea nueva sin DELETE."""
    sec_hits = _scan_fields_for_secrets(new_title, new_text)
    if sec_hits:
        tag = "secret_scanner_unavailable" if "secret_scanner_unavailable" in sec_hits else "secret_literal_detected"
        raise ValueError(f"{tag} in correct_fact_tx: {sec_hits}")
    conn = init_db(db_path)
    try:
        cur = conn.execute(
            "SELECT * FROM memories WHERE memory_id = ? AND t_expired IS NULL ORDER BY version_seq DESC LIMIT 1",
            (memory_id,),
        ).fetchone()
        if cur is None:
            raise ValueError(f"memory_id activo no encontrado: {memory_id}")
        tx_now = _canonical_utc_iso(t_created, default=_utc_now_iso())
        conn.execute(
            "UPDATE memories SET t_expired = ? WHERE version_seq = ?",
            (tx_now, cur["version_seq"]),
        )
        title = _sanitize_title(new_title) if new_title is not None else cur["title"]
        toks = tokenize(f"{title} {new_text}")
        content_hash = hashlib.sha256(new_text.encode("utf-8")).hexdigest()
        conn.execute(
            """
            INSERT INTO memories (
                memory_id, kind, title, text, content_hash, source_ref,
                t_valid, t_invalid, t_created, t_expired, supersedes_id,
                eigen_status, discard_condition, amac_score, tokens_json, session_ids_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)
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
                cur["session_ids_json"],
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
        # M5 + M9: Default as_of to current UTC instant and normalize all query instants to UTC Z.
        eff_as_of = _canonical_utc_iso(as_of) if as_of else _utc_now_iso()
        eff_as_of_tx = _canonical_utc_iso(as_of_tx) if as_of_tx else None
        clauses: list[str] = ["t_valid <= ? AND (t_invalid IS NULL OR t_invalid > ?)"]
        params: list[Any] = [eff_as_of, eff_as_of]
        if eff_as_of_tx:
            clauses.append("t_created <= ? AND (t_expired IS NULL OR t_expired > ?)")
            params.extend([eff_as_of_tx, eff_as_of_tx])
        else:
            clauses.append("t_expired IS NULL")

        where_sql = " AND ".join(clauses)
        selected_rows = conn.execute(
            f"SELECT * FROM memories WHERE {where_sql} ORDER BY version_seq ASC",
            params,
        ).fetchall()
        # Contexto completo visible en ese instante de transacción para resolver anclas supersedes_id
        if eff_as_of_tx:
            all_tx_rows = conn.execute(
                "SELECT * FROM memories WHERE t_created <= ? AND (t_expired IS NULL OR t_expired > ?) ORDER BY version_seq ASC",
                (eff_as_of_tx, eff_as_of_tx),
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

        # Expand registered project aliases so renaming a repository never causes amnesia
        alias_rows = conn.execute("SELECT alias, target FROM project_aliases").fetchall()
        expanded_query = query
        q_norm_alias = _strip_accents(query.lower())
        applied_aliases: list[str] = []
        for ar in alias_rows:
            al = str(ar["alias"])
            if re.search(rf"\b{re.escape(al)}\b", q_norm_alias):
                expanded_query = f"{expanded_query} {ar['target']}"
                applied_aliases.append(f"{al}->{ar['target']}")

        hits = retrieve_ranked_facts(
            expanded_query,
            fact_dicts,
            apply_bitemporal=True,
            apply_abstention=True,
            abs_threshold=min_score,
            limit=limit,
        )
        return {
            "query": query,
            "expanded_query": expanded_query if applied_aliases else query,
            "applied_aliases": applied_aliases,
            "as_of": as_of,
            "as_of_tx": as_of_tx,
            "abstained": len(hits) == 0,
            "hits": hits,
        }
    finally:
        conn.close()


_BLOCK_LABELS: dict[str, dict[str, str]] = {
    "en": {
        "title": "# Active Retentive-Protentive Memory Card (<= {max_bytes} B)",
        "handoff_title": "# Agent Handoff Memory Card (<= {max_bytes} B)",
        "invariants": "## Invariants [!]",
        "falsified": "## Falsified Branches [-]",
        "decisions": "## Active Decisions [x]",
        "aliases": "## Project Aliases",
    },
    "es": {
        "title": "# Bloque Retentivo-Protentivo (Shadow <= {max_bytes} B)",
        "handoff_title": "# Tarjeta de Traspaso de Memoria (<= {max_bytes} B)",
        "invariants": "## Invariantes [!]",
        "falsified": "## Ramas falsadas [-]",
        "decisions": "## Decisiones vigentes [x]",
        "aliases": "## Alias de proyecto",
    },
}


def build_retentive_block(
    db_path: Path,
    *,
    max_bytes: int = HARD_MAX_RETENTIVE_BYTES,
    lang: str = "en",
    as_of: str | None = None,
) -> dict[str, Any]:
    """Compile a bounded <= 2,048 B card with reserved quotas so Invariants & Falsified [-] are never starved."""
    if max_bytes <= 0 or max_bytes > HARD_MAX_RETENTIVE_BYTES:
        raise ValueError(
            f"max_bytes debe estar en [1, {HARD_MAX_RETENTIVE_BYTES}], recibido: {max_bytes}"
        )
    labels = _BLOCK_LABELS.get(lang, _BLOCK_LABELS["en"])
    eff_as_of = _canonical_utc_iso(as_of) if as_of else _utc_now_iso()
    conn = init_db(db_path)
    try:
        # M5 + M2: Filter by active validity window at as_of (default now) and prioritize eigen_promoted.
        rows = conn.execute(
            "SELECT memory_id, kind, title, discard_condition, t_valid, eigen_status FROM memories "
            "WHERE t_valid <= ? AND (t_invalid IS NULL OR t_invalid > ?) AND t_expired IS NULL "
            "ORDER BY CASE WHEN eigen_status = 'eigen_promoted' THEN 0 ELSE 1 END, t_valid DESC, memory_id ASC",
            (eff_as_of, eff_as_of),
        ).fetchall()
        invariants = [r for r in rows if r["kind"] == "invariant"]
        falsified = [r for r in rows if r["kind"] == "falsified_branch"]
        decisions = [r for r in rows if r["kind"] not in {"invariant", "falsified_branch"}]

        header_line = labels["title"].format(max_bytes=max_bytes)
        header_bytes = len((header_line + "\n").encode("utf-8"))
        # Reserve up to 72 bytes for an explicit omission notice when active memories overflow (M8)
        omission_reserve = 72
        avail = max(0, max_bytes - header_bytes - omission_reserve)

        def _pack_section(sec_title: str, items: list[sqlite3.Row], glyph: str, cap_bytes: int) -> tuple[list[str], int]:
            if not items or cap_bytes <= 0:
                return [], 0
            out_lines: list[str] = []
            used = 0
            h_chunk = len((sec_title + "\n").encode("utf-8"))
            if h_chunk > cap_bytes:
                return [], 0
            out_lines.append(sec_title)
            used += h_chunk
            added_any = False
            for r in items:
                safe_mid = _sanitize_title(str(r["memory_id"]))[:64]
                safe_t = _sanitize_title(str(r["title"]))[:90]
                line = f"- {glyph} {safe_mid}: {safe_t}"
                sz = len((line + "\n").encode("utf-8"))
                if used + sz > cap_bytes:
                    break
                out_lines.append(line)
                used += sz
                added_any = True
            return (out_lines, used) if added_any else ([], 0)

        inv_floor = int(avail * 0.30) if invariants else 0
        fal_floor = int(avail * 0.30) if falsified else 0

        inv_lines, inv_used = _pack_section(labels["invariants"], invariants, "[!]", inv_floor)
        fal_lines, fal_used = _pack_section(labels["falsified"], falsified, "[-]", fal_floor)

        rem_for_dec = max(0, avail - inv_used - fal_used)
        dec_lines, dec_used = _pack_section(labels["decisions"], decisions, "[x]", rem_for_dec)

        leftover = max(0, avail - inv_used - fal_used - dec_used)
        if leftover > 40 and invariants:
            inv_lines, inv_used = _pack_section(labels["invariants"], invariants, "[!]", inv_used + leftover)
            leftover = max(0, avail - inv_used - fal_used - dec_used)
        if leftover > 40 and falsified:
            fal_lines, fal_used = _pack_section(labels["falsified"], falsified, "[-]", fal_used + leftover)

        inv_ren = max(0, len(inv_lines) - 1)
        fal_ren = max(0, len(fal_lines) - 1)
        dec_ren = max(0, len(dec_lines) - 1)
        omitted_inv = len(invariants) - inv_ren
        omitted_fal = len(falsified) - fal_ren
        omitted_dec = len(decisions) - dec_ren
        omitted_total = omitted_inv + omitted_fal + omitted_dec

        lines = [header_line, *inv_lines, *fal_lines, *dec_lines]
        if omitted_total > 0:
            notice = (
                f"... {omitted_total} omitted (inv={omitted_inv}, falsified={omitted_fal}, dec={omitted_dec}); use `query`."
                if lang == "en"
                else f"... {omitted_total} omitidos (inv={omitted_inv}, falsadas={omitted_fal}, dec={omitted_dec}); consultar con `query`."
            )
            if len(("\n".join([*lines, notice]) + "\n").encode("utf-8")) <= max_bytes:
                lines.append(notice)

        block = "\n".join(lines) + "\n"
        encoded = block.encode("utf-8")
        if len(encoded) > max_bytes:
            block = encoded[:max_bytes].decode("utf-8", errors="ignore")
        sha = hashlib.sha256(block.encode("utf-8")).hexdigest()
        return {
            "max_bytes": max_bytes,
            "bytes_utf8": len(block.encode("utf-8")),
            "lang": lang,
            "sha256": sha,
            "invariants_count": len(invariants),
            "invariants_rendered": inv_ren,
            "falsified_count": len(falsified),
            "falsified_rendered": fal_ren,
            "active_count": len(invariants) + len(decisions),
            "decisions_rendered": dec_ren,
            "omitted_counts": {
                "invariants": omitted_inv,
                "falsified": omitted_fal,
                "decisions": omitted_dec,
                "total": omitted_total,
            },
            "block": block,
        }
    finally:
        conn.close()


def build_handoff_card(
    db_path: Path,
    *,
    max_bytes: int = 1536,
    lang: str = "en",
) -> dict[str, Any]:
    """Build a compact <= 1.5 KB cross-agent handoff card (aliases + invariants + falsified + decisions + SHA-256)."""
    if max_bytes <= 0 or max_bytes > HARD_MAX_RETENTIVE_BYTES:
        raise ValueError(f"max_bytes must be in [1, {HARD_MAX_RETENTIVE_BYTES}]")
    labels = _BLOCK_LABELS.get(lang, _BLOCK_LABELS["en"])
    aliases = list_project_aliases(db_path)["aliases"]
    alias_lines: list[str] = []
    alias_bytes = 0
    if aliases:
        alias_lines.append(labels["aliases"])
        for a in aliases[:5]:
            alias_lines.append(f"- `{a['alias']}` -> `{a['target']}`")
        alias_bytes = len(("\n".join(alias_lines) + "\n").encode("utf-8"))

    inner_budget = max(256, max_bytes - alias_bytes - 32)
    ret = build_retentive_block(db_path, max_bytes=min(HARD_MAX_RETENTIVE_BYTES, inner_budget), lang=lang)
    body_lines = ret["block"].splitlines()
    if body_lines:
        body_lines[0] = labels["handoff_title"].format(max_bytes=max_bytes)
    combined = "\n".join([*body_lines, *alias_lines]) + "\n"
    enc = combined.encode("utf-8")
    if len(enc) > max_bytes:
        combined = enc[:max_bytes].decode("utf-8", errors="ignore")
    return {
        "max_bytes": max_bytes,
        "bytes_utf8": len(combined.encode("utf-8")),
        "lang": lang,
        "sha256": hashlib.sha256(combined.encode("utf-8")).hexdigest(),
        "aliases_count": len(aliases),
        "invariants_rendered": ret["invariants_rendered"],
        "falsified_rendered": ret["falsified_rendered"],
        "decisions_rendered": ret["decisions_rendered"],
        "card": combined,
    }


def shadow_diff_against_s14(events_path: Path, *, include_rotated: bool = True) -> dict[str, Any]:
    """Read-only comparison of A-MAC + eigen rules against experience-events.jsonl (and rotated .gz siblings, M11)."""
    sources: list[Path] = []
    if include_rotated and events_path.parent.is_dir():
        sources.extend(sorted(events_path.parent.glob(f"{events_path.name}.*.gz")))
    if events_path.is_file():
        sources.append(events_path)
    if not sources:
        return {"events_path": str(events_path), "total_scanned": 0, "error": "events_file_missing"}

    inv_index = AmacInvertedIndex()
    existing_sets: list[tuple[str, set[str], str]] = []
    admitted = 0
    rejected_dup = 0
    rejected_score = 0
    eigen_promoted = 0
    staging_only = 0
    latencies: list[float] = []
    scanned = 0

    for src in sources:
        opener = gzip.open if src.suffix == ".gz" else open
        with opener(src, "rt", encoding="utf-8", errors="ignore") as fh:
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
                res = compute_amac_score(cand, existing_sets, inverted_index=inv_index)
                latencies.append((time.perf_counter() - t0) * 1000.0)
                if res["decision"] == "ADMIT":
                    admitted += 1
                    inv_index.add(cand["memory_id"], res["tokens"], res["norm_text"], res.get("subject_tokens"))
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
        "files_scanned": [s.name for s in sources],
        "total_scanned": scanned,
        "store_size_admitted": admitted,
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
    ing.add_argument("--input", required=True, help="JSONL file path or '-' for stdin")
    ing.add_argument("--redact-and-store", action="store_true", help="Sanitize detected secrets instead of fail-closed rejection")
    ing.add_argument("--json", action="store_true", dest="json_output")

    add_p = sub.add_parser("add", help="Add one memory inline with fail-closed secret guard")
    add_p.add_argument("--db", type=Path, default=DEFAULT_SHADOW_DB)
    add_p.add_argument("--kind", required=True, choices=sorted(TYPE_PRIORS.keys()))
    add_p.add_argument("--title", required=True)
    add_p.add_argument("--text", required=True)
    add_p.add_argument("--memory-id", default="")
    add_p.add_argument("--supersedes", dest="supersedes_id", default="")
    add_p.add_argument("--source-ref", default="cli:inline")
    add_p.add_argument("--discard-condition", default="")
    add_p.add_argument("--session-id", action="append", dest="session_ids", default=[])
    add_p.add_argument("--has-falsified-gate", action="store_true")
    add_p.add_argument("--t-valid", default="")
    add_p.add_argument("--check-conflicts", action="store_true")
    add_p.add_argument("--fail-on-conflict", action="store_true")
    add_p.add_argument("--redact-and-store", action="store_true")
    add_p.add_argument("--json", action="store_true", dest="json_output")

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
    rb.add_argument("--lang", choices=["en", "es"], default="en")
    rb.add_argument("--json", action="store_true", dest="json_output")

    hc = sub.add_parser("handoff-card", help="Export compact <= 1.5 KB cross-agent handoff card")
    hc.add_argument("--db", type=Path, default=DEFAULT_SHADOW_DB)
    hc.add_argument("--max-bytes", type=int, default=1536)
    hc.add_argument("--lang", choices=["en", "es"], default="en")
    hc.add_argument("--json", action="store_true", dest="json_output")

    aa = sub.add_parser("alias-add", help="Register a project/term alias to prevent rename amnesia")
    aa.add_argument("--db", type=Path, default=DEFAULT_SHADOW_DB)
    aa.add_argument("--alias", required=True)
    aa.add_argument("--target", required=True)
    aa.add_argument("--json", action="store_true", dest="json_output")

    al = sub.add_parser("alias-list", help="List registered project/term aliases")
    al.add_argument("--db", type=Path, default=DEFAULT_SHADOW_DB)
    al.add_argument("--json", action="store_true", dest="json_output")

    sd = sub.add_parser("shadow-diff")
    sd.add_argument("--events", type=Path, default=DEFAULT_EVENTS_LOG)
    sd.add_argument("--json", action="store_true", dest="json_output")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    rc = 0
    try:
        if args.cmd == "ingest":
            raw_text = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8")
            cands = [json.loads(ln) for ln in raw_text.splitlines() if ln.strip()]
            out = ingest_candidates(args.db, cands, redact_and_store=args.redact_and_store)
            if out.get("rejected_secret", 0) > 0:
                rc = 2
            elif any(d.get("reason") in {"conflict_requires_supersedes", "memory_id_conflict_requires_supersedes"} for d in out.get("decisions", [])):
                rc = 3
        elif args.cmd == "add":
            out, rc = add_memory_inline(
                args.db,
                kind=args.kind,
                title=args.title,
                text=args.text,
                memory_id=args.memory_id,
                supersedes_id=args.supersedes_id,
                source_ref=args.source_ref,
                discard_condition=args.discard_condition,
                session_ids=args.session_ids,
                has_falsified_gate=args.has_falsified_gate,
                t_valid=args.t_valid,
                check_conflicts=args.check_conflicts,
                fail_on_conflict=args.fail_on_conflict,
                redact_and_store=args.redact_and_store,
            )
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
            out = build_retentive_block(args.db, max_bytes=args.max_bytes, lang=args.lang)
        elif args.cmd == "handoff-card":
            out = build_handoff_card(args.db, max_bytes=args.max_bytes, lang=args.lang)
        elif args.cmd == "alias-add":
            out = add_project_alias(args.db, args.alias, args.target)
        elif args.cmd == "alias-list":
            out = list_project_aliases(args.db)
        else:
            out = shadow_diff_against_s14(args.events)
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    if args.json_output:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    elif args.cmd == "retentive-block":
        print(out["block"], end="")
    elif args.cmd == "handoff-card":
        print(out["card"], end="")
    else:
        print(str(out))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
