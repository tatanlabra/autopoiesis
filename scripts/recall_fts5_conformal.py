#!/usr/bin/env python3
"""recall_fts5_conformal.py — Motor híbrido de 2 etapas para recall-context.

Arquitectura desacoplada (respeta INV-S14-FREEZE en experience_memory.py hasta 2027-01-04):
  - Seguridad / elegibilidad fail-closed: exige filas ya filtradas por la puerta de elegibilidad
    de producción (`rag_context_rows()` / `allowed_context_ids`); nunca indexa ni puntúa contextos
    excluidos, revocados o `event_echo`.
  - Etapa 1 (Ranking):
      * `FTS5LexicalIndex`: SQLite FTS5 BM25 en C stdlib (`unicode61 remove_diacritics 2`,
        pesos explícitos `bm25(docs, 0.0, 0.0, title_weight, body_weight)` sobre columnas
        indexadas, agregación/deduplicación por documento padre ANTES del corte top-K).
      * `ExactNumpyVectorStore`: similitud coseno exacta `float32` con agregación por documento
        padre ANTES del corte top-K y validación estricta de forma, norma y finitud.
      * `convex_saturation_fuse`: fusión convexa saturada monótona
        `score(d) = w_dense * exact_dense_cos(d) + (1 - w_dense) * (bm25(d) / (bm25(d) + fts5_k))`
        con hidratación exacta del 100 % de los candidatos léxicos (sin truncado `dense = 0`).
  - Etapa 2 (Abstención conjunta *Bonferroni-Conformal*):
      * `conformal_quantile(scores, alpha)` aplica el cuantil finito exacto de Split-Conformal
        (Vovk et al., 2005): retorna `+inf` cuando `ceil((n + 1)*(1 - alpha)) > n` y exige
        admisión estricta `score > q` para garantizar cobertura finita `>= 1 - alpha` incluso con
        empates.
      * `JointConformalGate` calibra el evento conjunto de falsa admisión sobre TODAS las ramas
        (Rama A puramente densa con `alpha_a` + Rama B convexa corroborada con `alpha_b`,
        `alpha_a + alpha_b = alpha`, cota de unión `P(falsa admisión) <= alpha`).
      * Cuando `tau_dense_only` es `+inf` o `tau_convex` es `+inf`, la rama correspondiente
        bloquea el 100 % de los candidatos (imposible evadir la calibración).

Kill-switch por defecto APAGADO (`off`) hasta superar validación confirmatoria en `holdout-v3`
tras el cierre de `INV-S14-FREEZE` (`2027-01-04`): activar explícitamente con
`PENTA_RECALL_FTS5_CONFORMAL=on`.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import unicodedata
from dataclasses import asdict, dataclass
from typing import Any, Callable, Sequence

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]


STOPWORDS: frozenset[str] = frozenset(
    {
        "de", "la", "el", "en", "y", "a", "los", "las", "del", "se", "por", "con",
        "para", "un", "una", "unos", "unas", "que", "es", "al", "lo", "como", "mas",
        "o", "su", "sus", "si", "no", "pero", "sin", "sobre", "entre", "ya", "este",
        "esta", "estos", "estas", "ese", "esa", "son", "fue", "hay", "ser", "muy",
        "tambien", "cuando", "donde", "cual", "cuales", "todo", "toda",
        "the", "of", "to", "in", "and", "for", "is", "on", "with", "that", "this",
        "from", "by", "as", "are", "was", "were", "be", "or", "at", "an", "it",
        "not", "but", "into", "what", "how", "when", "where", "which", "who",
    }
)

_TOKEN_SPLIT_RE = re.compile(r"[0-9a-zA-ZÁÉÍÓÚÜÑáéíóúüñ]+(?:[._/-][0-9a-zA-ZÁÉÍÓÚÜÑáéíóúüñ]+)*")
_SUBTOKEN_RE = re.compile(r"[0-9a-z]{2,}")
_TECH_IDENT_RE = re.compile(
    r"(?i)\b(?:[a-z][a-z0-9]*(?:_[a-z0-9]+)+|[a-z][a-z0-9]*(?:-[a-z0-9]+){2,}"
    r"|[a-z0-9_.-]+\.(?:py|sh|md|yaml|yml|json|mjs|toml|sql|rs)"
    r"|[A-Z]{2,}_[A-Z0-9_]{2,}|DEC-\d{4,}|INV-[A-Z0-9-]+)\b"
)
_IDENT_BOUNDARY_FMT = r"(?<![0-9a-z_./-]){escaped}(?![0-9a-z_./-])"


def enabled_by_env() -> bool:
    """Default OFF (fail-closed) until confirmatory validation in holdout-v3 post-2027-01-04."""
    return os.getenv("PENTA_RECALL_FTS5_CONFORMAL", "off").strip().lower() in {
        "1",
        "on",
        "true",
        "yes",
    }


def fold_ascii_lower(text: str) -> str:
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def tokenize_for_matching(text: str) -> list[str]:
    folded = fold_ascii_lower(text)
    if not folded:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in _TOKEN_SPLIT_RE.findall(folded):
        parts = _SUBTOKEN_RE.findall(raw)
        if len(parts) > 1 and len(raw) <= 64 and raw not in STOPWORDS and raw not in seen:
            seen.add(raw)
            out.append(raw)
        for part in parts:
            if part not in STOPWORDS and part not in seen:
                seen.add(part)
                out.append(part)
    return out


def extract_technical_identifiers(query: str) -> list[str]:
    found = _TECH_IDENT_RE.findall(str(query or ""))
    out: list[str] = []
    seen: set[str] = set()
    for tok in found:
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            out.append(tok)
    return out


def canonical_source_doc(raw: str, fallback_cid: str = "") -> str:
    val = str(raw or "").strip().removeprefix("<workspace>/")
    if val:
        return val
    return str(fallback_cid or "").strip()


_ALLOWED_CURATION_STATUSES = frozenset(
    {
        "curated",
        "auto-curated",
        "auto_curated",
        "approved",
        "verified",
        "human_verified",
        "accepted",
    }
)
_BLOCKED_SCANNER_STATUSES = frozenset(
    {"rejected", "blocked", "secret_rejected", "failed", "denied"}
)


def filter_eligible_rows(
    rows: Sequence[dict[str, Any]],
    *,
    eligibility_fn: Callable[[dict[str, Any]], tuple[bool, str]] | None = None,
    include_unreviewed: bool = False,
    include_lessons: bool = False,
) -> list[dict[str, Any]]:
    """Enforce production eligibility & visibility filters before indexing or scoring.

    Even when `eligibility_fn` is omitted, applies a strict curation_status allowlist and
    blocks stale, sensitive, or scanner-rejected rows (fail-closed).
    """
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        cstatus = str(row.get("curation_status") or "").strip().lower()
        sstatus = str(row.get("scanner_status") or "").strip().lower()
        if bool(row.get("content_stale")) or bool(row.get("sensitive")) or bool(row.get("secret_rejected")):
            continue
        if sstatus in _BLOCKED_SCANNER_STATUSES:
            continue
        if row.get("scanner_finding_types"):
            continue
        if cstatus:
            if cstatus == "auto_unreviewed":
                if not include_unreviewed:
                    continue
            elif cstatus not in _ALLOWED_CURATION_STATUSES:
                continue
        if not include_lessons and str(row.get("context_kind") or "").strip().lower() == "lesson":
            continue
        if eligibility_fn is not None:
            ok, _reason = eligibility_fn(row)
            if not ok:
                continue
        out.append(row)
    return out


def _rows_fingerprint(rows: Sequence[dict[str, Any]]) -> str:
    """Hash ALL indexed content fields and eligibility markers so edits never serve stale FTS5."""
    h = hashlib.blake2b(digest_size=20)
    h.update(str(len(rows)).encode("ascii"))
    for row in rows:
        parts = (
            str(row.get("context_id") or ""),
            str(row.get("source_document") or ""),
            str(row.get("source_hash") or ""),
            str(row.get("curation_status") or ""),
            str(row.get("context_kind") or ""),
            str(bool(row.get("content_stale", False))),
            str(row.get("title") or ""),
            str(row.get("summary") or ""),
            str(row.get("decision") or ""),
            str(row.get("outcome") or ""),
        )
        h.update(b"\x1e")
        for p in parts:
            h.update(p.encode("utf-8", errors="ignore"))
            h.update(b"\x1f")
    return h.hexdigest()


class FTS5LexicalIndex:
    """In-memory SQLite FTS5 BM25 index over production-eligible recall rows.

    Schema columns: (0: cid UNINDEXED, 1: sd UNINDEXED, 2: title, 3: body).
    BM25 weights are passed explicitly as `bm25(docs, 0.0, 0.0, title_weight, body_weight)`.
    Deduplication by parent document happens inside SQL (`GROUP BY sd`) BEFORE top-K truncation.
    """

    def __init__(self, *, title_weight: float = 2.0, body_weight: float = 1.0) -> None:
        if not (math.isfinite(title_weight) and title_weight >= 0.0):
            raise ValueError(f"invalid title_weight: {title_weight}")
        if not (math.isfinite(body_weight) and body_weight >= 0.0):
            raise ValueError(f"invalid body_weight: {body_weight}")
        self.title_weight = float(title_weight)
        self.body_weight = float(body_weight)
        self._conn: sqlite3.Connection | None = None
        self._fingerprint: str = ""
        self._doc_tokens: dict[str, set[str]] = {}
        self._doc_raw_lower: dict[str, str] = {}
        self._doc_meta: dict[str, dict[str, Any]] = {}
        self._allowed_cids: set[str] = set()
        self._allowed_cid_to_doc: dict[str, str] = {}

    @property
    def fingerprint(self) -> str:
        return self._fingerprint

    @property
    def doc_count(self) -> int:
        return len(self._doc_tokens)

    @property
    def allowed_context_ids(self) -> set[str]:
        return set(self._allowed_cids)

    @property
    def allowed_source_docs(self) -> set[str]:
        return set(self._doc_meta.keys())

    @property
    def allowed_cid_to_doc(self) -> dict[str, str]:
        return dict(self._allowed_cid_to_doc)

    def ensure_built(
        self,
        rows: Sequence[dict[str, Any]],
        *,
        eligibility_fn: Callable[[dict[str, Any]], tuple[bool, str]] | None = None,
        include_unreviewed: bool = False,
        include_lessons: bool = False,
    ) -> bool:
        """Filter eligible rows and rebuild index if content fingerprint changed."""
        eligible = filter_eligible_rows(
            rows,
            eligibility_fn=eligibility_fn,
            include_unreviewed=include_unreviewed,
            include_lessons=include_lessons,
        )
        fp = _rows_fingerprint(eligible)
        if self._conn is not None and fp == self._fingerprint:
            return False
        if self._conn is not None:
            self._conn.close()
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE VIRTUAL TABLE docs USING fts5("
            "cid UNINDEXED, sd UNINDEXED, title, body, "
            "tokenize='unicode61 remove_diacritics 2')"
        )
        batch: list[tuple[str, str, str, str]] = []
        doc_tokens: dict[str, set[str]] = {}
        doc_raw_lower: dict[str, str] = {}
        doc_meta: dict[str, dict[str, Any]] = {}
        allowed_cids: set[str] = set()
        allowed_cid_to_doc: dict[str, str] = {}

        for row in eligible:
            cid = str(row.get("context_id") or "")
            sd_orig = str(row.get("source_document") or "")
            sd = canonical_source_doc(sd_orig, cid)
            if not sd:
                continue
            if cid:
                allowed_cids.add(cid)
                allowed_cid_to_doc[cid] = sd
            title = str(row.get("title") or "")
            path_tokens = sd.replace("/", " ").replace("_", " ").replace("-", " ")
            title_field = f"{title} {path_tokens}".strip()
            body_field = " ".join(
                str(row.get(k) or "") for k in ("summary", "decision", "outcome")
            ).strip()
            extra_split = " ".join(tokenize_for_matching(f"{title} {sd}"))
            batch.append((cid, sd, f"{title_field} {extra_split}".strip(), body_field))

            toks = set(tokenize_for_matching(f"{title} {sd} {body_field}"))
            if sd in doc_tokens:
                doc_tokens[sd].update(toks)
                doc_raw_lower[sd] = (
                    doc_raw_lower[sd] + " " + fold_ascii_lower(f"{title} {sd} {body_field}")
                )
                if cid and cid not in doc_meta[sd]["context_ids"]:
                    doc_meta[sd]["context_ids"].append(cid)
            else:
                doc_tokens[sd] = toks
                doc_raw_lower[sd] = fold_ascii_lower(f"{title} {sd} {body_field}")
                doc_meta[sd] = {
                    "source_document": sd_orig,
                    "canonical_source_document": sd,
                    "context_id": cid,
                    "context_ids": [cid] if cid else [],
                    "source_type": str(row.get("source_type") or ""),
                    "context_kind": str(row.get("context_kind") or ""),
                    "is_handoff": str(row.get("context_kind") or "") == "handoff"
                    or "handoff" in sd.lower(),
                }

        conn.executemany("INSERT INTO docs(cid, sd, title, body) VALUES (?, ?, ?, ?)", batch)
        self._conn = conn
        self._fingerprint = fp
        self._doc_tokens = doc_tokens
        self._doc_raw_lower = doc_raw_lower
        self._doc_meta = doc_meta
        self._allowed_cids = allowed_cids
        self._allowed_cid_to_doc = allowed_cid_to_doc
        return True

    def search(self, query: str, *, limit: int = 80) -> list[dict[str, Any]]:
        """Query FTS5 BM25, aggregating MAX score per parent doc BEFORE applying LIMIT."""
        if self._conn is None or limit <= 0:
            return []
        toks = tokenize_for_matching(query)
        if not toks:
            return []
        clean_terms: list[str] = []
        for t in toks[:24]:
            safe = t.replace('"', "")
            if len(safe) >= 2:
                clean_terms.append(f'"{safe}"')
        if not clean_terms:
            return []
        q_expr = " OR ".join(clean_terms)
        # Columns 0 & 1 (cid, sd) are UNINDEXED -> pass 0.0, 0.0 explicitly before title & body!
        # MATERIALIZED prevents SQLite query flattening from moving bm25() inside MAX().
        cur = self._conn.execute(
            "WITH matched AS MATERIALIZED ("
            "  SELECT sd, cid, -bm25(docs, 0.0, 0.0, ?, ?) AS score "
            "  FROM docs WHERE docs MATCH ?"
            ") "
            "SELECT sd, cid, MAX(score) AS best_score "
            "FROM matched GROUP BY sd ORDER BY best_score DESC, sd ASC LIMIT ?",
            (self.title_weight, self.body_weight, q_expr, int(limit)),
        )
        raw_rows = cur.fetchall()

        return [
            {
                "context_id": cid,
                "context_ids": list((self._doc_meta.get(sd) or {}).get("context_ids") or ([cid] if cid else [])),
                "source_document": sd,
                "fts5_bm25": max(0.0, float(score)),
            }
            for sd, cid, score in raw_rows
        ]

    def metadata_for(self, sd: str) -> dict[str, Any]:
        return dict(self._doc_meta.get(canonical_source_doc(sd)) or {})

    def token_coverage(self, query: str, sd: str) -> float:
        q_toks = set(tokenize_for_matching(query))
        if not q_toks:
            return 0.0
        d_toks = self._doc_tokens.get(canonical_source_doc(sd))
        if not d_toks:
            return 0.0
        return len(q_toks & d_toks) / float(len(q_toks))

    def exact_identifier_hit(self, query: str, sd: str) -> float:
        """Exact boundary-delimited identifier matching (never matches prefixes of longer identifiers)."""
        idents = extract_technical_identifiers(query)
        if not idents:
            return 0.0
        raw = self._doc_raw_lower.get(canonical_source_doc(sd), "")
        if not raw:
            return 0.0
        hits = 0
        for ident in idents:
            pat = _IDENT_BOUNDARY_FMT.format(escaped=re.escape(fold_ascii_lower(ident)))
            if re.search(pat, raw) is not None:
                hits += 1
        return hits / float(len(idents))

    def is_handoff(self, sd: str) -> bool:
        meta = self._doc_meta.get(canonical_source_doc(sd))
        if meta is not None:
            return bool(meta.get("is_handoff"))
        return "handoff" in sd.lower()

    def fast_path_search(
        self,
        query: str,
        *,
        limit: int = 5,
        min_bm25: float = 12.0,
        min_coverage: float = 0.60,
    ) -> list[dict[str, Any]] | None:
        idents = extract_technical_identifiers(query)
        if not idents:
            return None
        hits = self.search(query, limit=max(limit * 2, 10))
        if not hits:
            return None
        top = hits[0]
        sd = top["source_document"]
        if (
            top["fts5_bm25"] >= min_bm25
            and self.exact_identifier_hit(query, sd) >= 1.0
            and self.token_coverage(query, sd) >= min_coverage
        ):
            out = []
            for h in hits[:limit]:
                hsd = h["source_document"]
                if h["fts5_bm25"] >= min_bm25 * 0.5 and self.exact_identifier_hit(query, hsd) > 0.0:
                    out.append(
                        {
                            "source_document": hsd,
                            "context_id": h["context_id"],
                            "context_ids": h.get("context_ids") or [],
                            "fts5_bm25": h["fts5_bm25"],
                            "fast_path": True,
                        }
                    )
            return out if out else None
        return None


class ExactNumpyVectorStore:
    """In-memory exact L2-normalized float32 cosine store with strict validation and parent aggregation
    BEFORE top-K selection (so 60 chunks of one parent never crowd out other documents)."""

    def __init__(
        self,
        doc_ids: Sequence[str],
        vectors: Any,
        *,
        context_ids: Sequence[str] | None = None,
    ) -> None:
        if np is None:
            raise RuntimeError("numpy is required for ExactNumpyVectorStore")
        arr64 = np.asarray(vectors, dtype=np.float64)
        if arr64.ndim != 2 or len(doc_ids) != arr64.shape[0]:
            raise ValueError("doc_ids length must match vectors.shape[0]")
        if arr64.shape[0] > 0 and not np.all(np.isfinite(arr64)):
            raise ValueError("vectors must contain only finite values (no NaN/Inf)")
        if context_ids is not None and len(context_ids) != len(doc_ids):
            raise ValueError("context_ids length must match doc_ids length")

        # Compute L2 norms in float64 to avoid float32 overflow on large finite vectors like [1e30, 1e30]
        norms = np.linalg.norm(arr64, axis=1, keepdims=True)
        if arr64.shape[0] > 0 and (not np.all(np.isfinite(norms)) or np.any(norms <= 0.0)):
            raise ValueError("vectors must have finite strictly positive L2 norm")

        normed = (arr64 / norms).astype(np.float32)
        if arr64.shape[0] > 0 and (
            not np.all(np.isfinite(normed))
            or np.any(np.linalg.norm(normed.astype(np.float64), axis=1) <= 0.0)
        ):
            raise ValueError("normalized float32 vectors must remain finite and non-zero")
        self._matrix = normed
        self._doc_ids = [canonical_source_doc(d) for d in doc_ids]
        self._context_ids = [str(c) for c in context_ids] if context_ids is not None else [""] * len(doc_ids)

        # Map each unique parent doc -> group integer index for vectorized np.maximum.at aggregation!
        unique_docs: list[str] = []
        doc_to_gid: dict[str, int] = {}
        row_gids: list[int] = []
        doc_indices: dict[str, list[int]] = {}
        doc_cids: dict[str, list[str]] = {}
        for idx, sd in enumerate(self._doc_ids):
            if not sd:
                raise ValueError(f"empty canonical doc_id at row {idx}")
            gid = doc_to_gid.get(sd)
            if gid is None:
                gid = len(unique_docs)
                doc_to_gid[sd] = gid
                unique_docs.append(sd)
            row_gids.append(gid)
            doc_indices.setdefault(sd, []).append(idx)
            cid = self._context_ids[idx]
            if cid:
                doc_cids.setdefault(sd, []).append(cid)

        self._unique_docs = unique_docs
        self._row_gids = np.asarray(row_gids, dtype=np.int64)
        self._doc_indices = doc_indices
        self._doc_cids = doc_cids

    @property
    def shape(self) -> tuple[int, int]:
        return (int(self._matrix.shape[0]), int(self._matrix.shape[1]))

    @property
    def unique_doc_count(self) -> int:
        return len(self._unique_docs)

    @property
    def memory_bytes(self) -> int:
        return int(self._matrix.nbytes)

    def _validate_query(self, query_vec: Sequence[float]) -> Any:
        q64 = np.asarray(query_vec, dtype=np.float64)
        if q64.ndim != 1 or (self._matrix.shape[0] > 0 and q64.shape[0] != self._matrix.shape[1]):
            raise ValueError(
                f"query vector shape {q64.shape} incompatible with store dim {self._matrix.shape[1]}"
            )
        if not np.all(np.isfinite(q64)):
            raise ValueError("query vector contains NaN or Inf")
        norm = float(np.linalg.norm(q64))
        if not math.isfinite(norm) or norm <= 0.0:
            raise ValueError("query vector must have finite strictly positive L2 norm")
        q32 = (q64 / norm).astype(np.float32)
        if not np.all(np.isfinite(q32)) or float(np.linalg.norm(q32.astype(np.float64))) <= 0.0:
            raise ValueError("normalized query vector must remain finite and non-zero")
        return q32

    def _row_allowed(
        self,
        idx: int,
        allowed_source_docs: set[str] | None,
        allowed_context_ids: set[str] | None,
        allowed_cid_to_doc: dict[str, str] | None = None,
    ) -> bool:
        sd = self._doc_ids[idx]
        cid = self._context_ids[idx]
        if allowed_cid_to_doc is not None:
            return bool(cid) and allowed_cid_to_doc.get(cid) == sd
        if allowed_source_docs is not None and sd not in allowed_source_docs:
            return False
        if allowed_context_ids is not None:
            if not cid or cid not in allowed_context_ids:
                return False
        return True

    def search(
        self,
        query_vec: Sequence[float],
        *,
        limit: int = 60,
        allowed_source_docs: set[str] | None = None,
        allowed_context_ids: set[str] | None = None,
        allowed_cid_to_doc: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Filter eligible (context_id, source_document) rows BEFORE matmul, then aggregate MAX per doc."""
        if self._matrix.shape[0] == 0 or limit <= 0:
            return []
        q = self._validate_query(query_vec)
        n_docs = len(self._unique_docs)
        doc_scores = np.full(n_docs, -np.inf, dtype=np.float32)

        has_filter = (
            allowed_cid_to_doc is not None
            or allowed_source_docs is not None
            or allowed_context_ids is not None
        )
        if not has_filter:
            chunk_scores = self._matrix @ q
            np.maximum.at(doc_scores, self._row_gids, chunk_scores)
        else:
            row_ok = np.fromiter(
                (
                    self._row_allowed(i, allowed_source_docs, allowed_context_ids, allowed_cid_to_doc)
                    for i in range(len(self._doc_ids))
                ),
                dtype=bool,
                count=len(self._doc_ids),
            )
            if not np.any(row_ok):
                return []
            # Score ONLY eligible rows (revoked vectors are never multiplied!)
            eligible_scores = self._matrix[row_ok] @ q
            np.maximum.at(doc_scores, self._row_gids[row_ok], eligible_scores)

        valid_gids = np.flatnonzero(np.isfinite(doc_scores))
        if valid_gids.size == 0:
            return []
        k = min(int(limit), int(valid_gids.size))
        valid_scores = doc_scores[valid_gids]
        if k < valid_gids.size:
            part = np.argpartition(valid_scores, -k)[-k:]
            top_gids = valid_gids[part[np.argsort(valid_scores[part])[::-1]]]
        else:
            top_gids = valid_gids[np.argsort(valid_scores)[::-1]]

        out: list[dict[str, Any]] = []
        for gid in top_gids:
            sd = self._unique_docs[int(gid)]
            raw_cids = self._doc_cids.get(sd) or []
            if allowed_cid_to_doc is not None:
                cids = [c for c in raw_cids if allowed_cid_to_doc.get(c) == sd]
            elif allowed_context_ids is not None:
                cids = [c for c in raw_cids if c in allowed_context_ids]
            else:
                cids = list(raw_cids)
            out.append(
                {
                    "source_document": sd,
                    "context_id": cids[0] if cids else "",
                    "context_ids": cids,
                    "dense_cos": float(doc_scores[int(gid)]),
                }
            )
        return out

    def max_cosine_for_docs(
        self,
        query_vec: Sequence[float],
        doc_ids: Sequence[str],
        *,
        allowed_source_docs: set[str] | None = None,
        allowed_context_ids: set[str] | None = None,
        allowed_cid_to_doc: dict[str, str] | None = None,
    ) -> dict[str, float]:
        """Exact max cosine similarity for ALL requested eligible documents (strict pair check before matmul)."""
        if self._matrix.shape[0] == 0 or not doc_ids:
            return {}
        q = self._validate_query(query_vec)
        out: dict[str, float] = {}
        for raw_sd in doc_ids:
            sd = canonical_source_doc(raw_sd)
            if allowed_source_docs is not None and sd not in allowed_source_docs:
                continue
            idxs = self._doc_indices.get(sd)
            if not idxs:
                continue
            if allowed_cid_to_doc is not None:
                idxs = [i for i in idxs if allowed_cid_to_doc.get(self._context_ids[i]) == sd]
            elif allowed_context_ids is not None:
                idxs = [i for i in idxs if self._context_ids[i] in allowed_context_ids]
            if not idxs:
                continue
            out[sd] = float(np.max(self._matrix[idxs] @ q))
        return out


def convex_saturation_fuse(
    *,
    dense_hits: Sequence[dict[str, Any]],
    fts5_hits: Sequence[dict[str, Any]],
    vector_store: ExactNumpyVectorStore | None = None,
    query_vec: Sequence[float] | None = None,
    w_dense: float = 0.68,
    fts5_k: float = 8.0,
    allowed_source_docs: set[str] | None = None,
    allowed_context_ids: set[str] | None = None,
    allowed_cid_to_doc: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Monotone convex saturation fusion over ExactNumpy dense cosine + SQLite FTS5 BM25.

    Validates 0 <= w_dense <= 1, fts5_k > 0, and finite scores. Enforces strict
    `(context_id, source_document)` pair eligibility BEFORE scoring (rejecting revoked-chunk
    piggybacking), hydrates 100% of unhydrated candidates when `vector_store` and `query_vec`
    are provided, and marks `dense_hydrated=True` ONLY when an explicit dense score exists.
    """
    if not (math.isfinite(w_dense) and 0.0 <= w_dense <= 1.0):
        raise ValueError(f"w_dense must be finite in [0, 1], got {w_dense}")
    if not (math.isfinite(fts5_k) and fts5_k > 0.0):
        raise ValueError(f"fts5_k must be finite and > 0, got {fts5_k}")

    def _validate_item_identity(sd: str, cid: str, raw_cids: list[str]) -> list[str] | None:
        if allowed_source_docs is not None and sd not in allowed_source_docs:
            return None
        all_cids: list[str] = []
        if cid:
            all_cids.append(cid)
        for c in raw_cids:
            cs = str(c or "")
            if cs and cs not in all_cids:
                all_cids.append(cs)
        if allowed_cid_to_doc is not None:
            # Strict pair check: must have at least one cid, primary cid (if given) MUST map to sd,
            # and EVERY attached context_id MUST map to sd (no revoked-chunk score piggybacking!)
            if not all_cids:
                return None
            if cid and allowed_cid_to_doc.get(cid) != sd:
                return None
            if any(allowed_cid_to_doc.get(c) != sd for c in all_cids):
                return None
            return all_cids
        if allowed_context_ids is not None:
            if not all_cids:
                return None
            if cid and cid not in allowed_context_ids:
                return None
            if any(c not in allowed_context_ids for c in all_cids):
                return None
            return all_cids
        return all_cids

    pool: dict[str, dict[str, Any]] = {}
    needs_hydration: list[str] = []
    for item in dense_hits:
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else item
        cid = str(payload.get("context_id") or item.get("context_id") or "")
        sd = canonical_source_doc(
            str(payload.get("source_document") or item.get("source_document") or ""),
            cid,
        )
        if not sd:
            continue
        raw_cids = list(item.get("context_ids") or [])
        if isinstance(payload, dict) and payload is not item and payload.get("context_ids"):
            raw_cids.extend(list(payload.get("context_ids") or []))
        cids = _validate_item_identity(sd, cid, raw_cids)
        if cids is None:
            continue
        raw_val = item.get("dense_cos") if "dense_cos" in item else item.get("score")
        has_dense = raw_val is not None
        if has_dense:
            raw_sc = float(raw_val)
            if not math.isfinite(raw_sc):
                raise ValueError(f"non-finite dense score for {sd}: {raw_sc}")
            sc = max(0.0, min(1.0, raw_sc))
        else:
            sc = 0.0
        if sd not in pool:
            pool[sd] = {
                "source_document": sd,
                "context_id": cids[0] if cids else cid,
                "context_ids": cids,
                "dense_cos": sc,
                "dense_hydrated": has_dense,
                "fts5_bm25": 0.0,
            }
            if not has_dense:
                needs_hydration.append(sd)
        else:
            if has_dense:
                pool[sd]["dense_cos"] = max(pool[sd]["dense_cos"], sc)
                pool[sd]["dense_hydrated"] = True
            for c in cids:
                if c and c not in pool[sd]["context_ids"]:
                    pool[sd]["context_ids"].append(c)

    for item in fts5_hits:
        f_payload = item.get("payload") if isinstance(item.get("payload"), dict) else item
        cid = str(f_payload.get("context_id") or item.get("context_id") or "")
        sd = canonical_source_doc(
            str(f_payload.get("source_document") or item.get("source_document") or ""),
            cid,
        )
        if not sd:
            continue
        raw_cids = list(item.get("context_ids") or [])
        if isinstance(f_payload, dict) and f_payload is not item and f_payload.get("context_ids"):
            raw_cids.extend(list(f_payload.get("context_ids") or []))
        cids = _validate_item_identity(sd, cid, raw_cids)
        if cids is None:
            continue
        raw_bm = float(item.get("fts5_bm25", item.get("score", 0.0)) or 0.0)
        if not math.isfinite(raw_bm):
            raise ValueError(f"non-finite fts5_bm25 score for {sd}: {raw_bm}")
        bm = max(0.0, raw_bm)
        if sd not in pool:
            pool[sd] = {
                "source_document": sd,
                "context_id": cids[0] if cids else cid,
                "context_ids": cids,
                "dense_cos": 0.0,
                "dense_hydrated": False,
                "fts5_bm25": bm,
            }
            needs_hydration.append(sd)
        else:
            pool[sd]["fts5_bm25"] = max(pool[sd]["fts5_bm25"], bm)
            for c in cids:
                if c and c not in pool[sd]["context_ids"]:
                    pool[sd]["context_ids"].append(c)

    if vector_store is not None and query_vec is not None and needs_hydration:
        unhydrated_docs = [sd for sd in dict.fromkeys(needs_hydration) if not pool[sd]["dense_hydrated"]]
        if unhydrated_docs:
            exact_map = vector_store.max_cosine_for_docs(
                query_vec,
                unhydrated_docs,
                allowed_source_docs=allowed_source_docs,
                allowed_context_ids=allowed_context_ids,
                allowed_cid_to_doc=allowed_cid_to_doc,
            )
            for sd, cos_val in exact_map.items():
                if sd in pool and math.isfinite(cos_val):
                    pool[sd]["dense_cos"] = max(pool[sd]["dense_cos"], max(0.0, min(1.0, cos_val)))
                    pool[sd]["dense_hydrated"] = True

    w_lex = 1.0 - w_dense
    out: list[dict[str, Any]] = []
    for ent in pool.values():
        d = ent["dense_cos"]
        f = ent["fts5_bm25"]
        f_sat = (f / (f + fts5_k)) if f > 0.0 else 0.0
        ent["fts5_sat"] = round(f_sat, 6)
        ent["convex_score"] = w_dense * d + w_lex * f_sat
        out.append(ent)

    out.sort(
        key=lambda e: (e["convex_score"], e["dense_cos"], e["fts5_bm25"], e["source_document"]),
        reverse=True,
    )
    return out


def rrf_fuse_documents(
    *,
    dense_hits: Sequence[dict[str, Any]],
    fts5_hits: Sequence[dict[str, Any]],
    sparse_hits: Sequence[dict[str, Any]] = (),
    k: float = 60.0,
    w_dense: float = 1.0,
    w_fts5: float = 1.0,
    w_sparse: float = 0.5,
) -> list[dict[str, Any]]:
    if not (math.isfinite(k) and k > 0.0):
        raise ValueError(f"k must be finite and > 0, got {k}")
    pool: dict[str, dict[str, Any]] = {}

    def _entry(sd: str, cid: str) -> dict[str, Any]:
        if sd not in pool:
            pool[sd] = {
                "source_document": sd,
                "context_id": cid,
                "context_ids": [cid] if cid else [],
                "dense_cos": 0.0,
                "dense_rank": None,
                "fts5_bm25": 0.0,
                "fts5_rank": None,
                "sparse_bm25": 0.0,
                "sparse_rank": None,
                "rrf_score": 0.0,
            }
        elif cid and cid not in pool[sd]["context_ids"]:
            pool[sd]["context_ids"].append(cid)
        return pool[sd]

    def _ingest(
        items: Sequence[dict[str, Any]],
        score_key: str,
        out_score_key: str,
        rank_key: str,
        weight: float,
    ) -> None:
        if weight <= 0.0:
            return
        seen: set[str] = set()
        rk = 0
        for item in items:
            payload = item.get("payload") if isinstance(item.get("payload"), dict) else item
            cid = str(payload.get("context_id") or item.get("context_id") or "")
            sd = canonical_source_doc(
                str(payload.get("source_document") or item.get("source_document") or ""),
                cid,
            )
            if not sd or sd in seen:
                continue
            seen.add(sd)
            rk += 1
            ent = _entry(sd, cid)
            raw_sc = float(item.get(score_key, item.get("score", 0.0)) or 0.0)
            if math.isfinite(raw_sc):
                ent[out_score_key] = max(float(ent[out_score_key]), raw_sc)
            ent[rank_key] = rk
            ent["rrf_score"] += weight / (k + rk)

    _ingest(dense_hits, "dense_cos", "dense_cos", "dense_rank", w_dense)
    _ingest(fts5_hits, "fts5_bm25", "fts5_bm25", "fts5_rank", w_fts5)
    _ingest(sparse_hits, "sparse_bm25", "sparse_bm25", "sparse_rank", w_sparse)

    return sorted(
        pool.values(),
        key=lambda d: (d["rrf_score"], d["dense_cos"], d["fts5_bm25"], d["source_document"]),
        reverse=True,
    )


def conformal_quantile(scores: Sequence[float], alpha: float) -> float:
    """Exact finite-sample Split-Conformal quantile q_{1-alpha} (Vovk et al., 2005).

    Given n exchangeable nonconformity scores from negative calibration queries:
      k = ceil((n + 1) * (1 - alpha))
    - If k > n (e.g., n < 19 when alpha = 0.05), NO finite sample quantile guarantees
      coverage >= 1 - alpha -> returns `+math.inf` (strict fail-closed).
    - Otherwise returns the k-th smallest score (1-indexed: ordered[k - 1]).
    - Callers MUST test strict admission `score > q` so ties cannot erode coverage.
    """
    if not (math.isfinite(alpha) and 0.0 < alpha < 1.0):
        raise ValueError(f"alpha must be finite in (0, 1), got {alpha}")
    n = len(scores)
    if n == 0:
        return math.inf
    vals = [float(s) for s in scores]
    if not all(math.isfinite(v) for v in vals):
        raise ValueError("calibration scores must be finite")
    ordered = sorted(vals)
    k = math.ceil((n + 1) * (1.0 - alpha))
    if k > n:
        return math.inf
    return ordered[max(0, k - 1)]


@dataclass(frozen=True)
class JointConformalSpec:
    """Joint Bonferroni-Conformal gate specification covering ALL admission branches.

    FAIL-CLOSED BY DEFAULT: an uncalibrated `JointConformalSpec()` sets BOTH branches to `+inf`
    so zero candidates are admitted until calibrated via `calibrate_joint_bonferroni_conformal()`
    (with sufficient negative samples) or explicitly constructed with finite exploratory thresholds.
    Also freezes `candidate_pool_size` so calibration and inference evaluate the exact same
    candidate universe.
    """

    w_dense: float = 0.68
    fts5_k: float = 8.0
    tau_dense_branch_a_default: float = math.inf
    tau_dense_branch_a_handoff: float = math.inf
    tau_convex_branch_b: float = math.inf
    dense_floor_branch_b: float = 0.44
    min_fts5_branch_b: float = 5.5
    min_cov_branch_b: float = 0.15
    retrieval_pool_limit: int = 80
    candidate_pool_size: int = 25
    calibration_mode: str = "uncalibrated_fail_closed"
    alpha_target: float = 0.05
    calibration_n_neg: int = 0
    raw_quantile_branch_a: float = math.inf
    raw_quantile_branch_b: float = math.inf

    def to_json(self) -> str:
        d = asdict(self)
        for k in (
            "tau_dense_branch_a_default",
            "tau_dense_branch_a_handoff",
            "tau_convex_branch_b",
            "raw_quantile_branch_a",
            "raw_quantile_branch_b",
        ):
            if isinstance(d[k], float) and math.isinf(d[k]):
                d[k] = "Infinity"
        return json.dumps(d, indent=2, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str) -> "JointConformalSpec":
        d = json.loads(raw)
        for k in (
            "tau_dense_branch_a_default",
            "tau_dense_branch_a_handoff",
            "tau_convex_branch_b",
            "raw_quantile_branch_a",
            "raw_quantile_branch_b",
        ):
            if d.get(k) == "Infinity":
                d[k] = math.inf
        return cls(**d)


def calibrate_joint_bonferroni_conformal(
    neg_branch_a_max_dense: Sequence[float],
    neg_branch_b_max_convex: Sequence[float],
    *,
    alpha: float,
    alpha_share_a: float = 0.5,
    w_dense: float = 0.68,
    fts5_k: float = 8.0,
    min_floor_dense_default: float = 0.56,
    min_floor_dense_handoff: float = 0.62,
    min_floor_convex: float = 0.50,
    dense_floor_branch_b: float = 0.44,
    min_fts5_branch_b: float = 5.5,
    min_cov_branch_b: float = 0.15,
    retrieval_pool_limit: int = 80,
    candidate_pool_size: int = 25,
    calibration_mode: str = "joint_bonferroni_conformal",
) -> JointConformalSpec:
    """Calibrate Branch A and Branch B jointly via Bonferroni-Conformal (union bound <= alpha).

    Note: for finite n negatives, finite-sample joint coverage at level `1 - alpha` requires
    `n >= ceil(1 / min(alpha_a, alpha_b)) - 1`. For example, with `alpha_a = alpha_b = alpha / 2`:
      - `alpha = 0.10` (`alpha/2 = 0.05`) requires `n >= 19` negatives;
      - `alpha = 0.05` (`alpha/2 = 0.025`) requires `n >= 39` negatives.
    If `n` is smaller, `conformal_quantile` returns `+inf` (strict fail-closed) instead of
    claiming a false coverage guarantee.
    """
    if not (0.0 < alpha < 1.0 and 0.0 < alpha_share_a < 1.0):
        raise ValueError("alpha and alpha_share_a must lie strictly in (0, 1)")
    if retrieval_pool_limit <= 0 or candidate_pool_size <= 0:
        raise ValueError("retrieval_pool_limit and candidate_pool_size must be > 0")
    alpha_a = alpha * alpha_share_a
    alpha_b = alpha * (1.0 - alpha_share_a)
    q_a = conformal_quantile(neg_branch_a_max_dense, alpha=alpha_a)
    q_b = conformal_quantile(neg_branch_b_max_convex, alpha=alpha_b)
    # Apply conservative floors ONLY upward (never lower a conformal quantile below q!)
    tau_a_def = max(q_a, min_floor_dense_default)
    tau_a_ho = max(q_a, min_floor_dense_handoff)
    tau_b = max(q_b, min_floor_convex)
    return JointConformalSpec(
        w_dense=w_dense,
        fts5_k=fts5_k,
        tau_dense_branch_a_default=tau_a_def,
        tau_dense_branch_a_handoff=tau_a_ho,
        tau_convex_branch_b=tau_b,
        dense_floor_branch_b=dense_floor_branch_b,
        min_fts5_branch_b=min_fts5_branch_b,
        min_cov_branch_b=min_cov_branch_b,
        retrieval_pool_limit=int(retrieval_pool_limit),
        candidate_pool_size=int(candidate_pool_size),
        calibration_mode=calibration_mode,
        alpha_target=alpha,
        calibration_n_neg=min(len(neg_branch_a_max_dense), len(neg_branch_b_max_convex)),
        raw_quantile_branch_a=q_a,
        raw_quantile_branch_b=q_b,
    )


def convex_conformal_admit(
    candidates: Sequence[dict[str, Any]],
    *,
    query: str,
    fts5_index: FTS5LexicalIndex,
    spec: JointConformalSpec,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Strict (`>`) joint-calibrated admission over the frozen `spec.candidate_pool_size` universe.

    Because both Branch A (`dense_cos > tau_a`) and Branch B (`convex_score > tau_b`) use
    strict inequality against jointly calibrated thresholds over the exact frozen candidate
    universe, `+inf` completely disables a branch and ties never violate conformal guarantees.
    """
    if limit <= 0 or spec.candidate_pool_size <= 0:
        return []
    admitted: list[dict[str, Any]] = []
    for cand in candidates[: spec.candidate_pool_size]:
        sd = str(cand.get("source_document") or "")
        d = float(cand.get("dense_cos") or 0.0)
        f = float(cand.get("fts5_bm25") or 0.0)
        sc = float(cand.get("convex_score") or 0.0)
        cov = fts5_index.token_coverage(query, sd)
        ho = fts5_index.is_handoff(sd)

        tau_a = spec.tau_dense_branch_a_handoff if ho else spec.tau_dense_branch_a_default
        branch_a = d > tau_a
        branch_b = (
            d >= spec.dense_floor_branch_b
            and sc > spec.tau_convex_branch_b
            and (f >= spec.min_fts5_branch_b or cov >= spec.min_cov_branch_b)
            and (cov > 0.0 or f >= spec.min_fts5_branch_b)
        )
        if branch_a or branch_b:
            admitted.append(
                {
                    **cand,
                    "token_coverage": round(cov, 4),
                    "admit_branch": "branch_a:dense_high" if branch_a else "branch_b:convex_conformal",
                }
            )
            if len(admitted) >= limit:
                break
    return admitted


class RecallFTS5ConformalEngine:
    """High-level 2-stage Convex Saturation + Joint Conformal engine (aligned 1:1 with audit).

    Security & statistical invariants:
    - Default kill-switch `PENTA_RECALL_FTS5_CONFORMAL=off` (fail-closed).
    - Every candidate (from `vector_store`, external `dense_hits`, or `fts5`) MUST pass the
      authoritative `allowed_source_docs` and `allowed_context_ids` built by `sync_rows()`.
    - NO uncalibrated fast-path bypass: every query passes through `convex_conformal_admit`
      over the frozen `spec.candidate_pool_size` universe.
    """

    def __init__(
        self,
        spec: JointConformalSpec | None = None,
        *,
        vector_store: ExactNumpyVectorStore | None = None,
        respect_env_switch: bool = True,
    ) -> None:
        self.spec = spec if spec is not None else JointConformalSpec()
        self.fts5 = FTS5LexicalIndex()
        self.vector_store = vector_store
        self.respect_env_switch = bool(respect_env_switch)

    def sync_rows(
        self,
        rows: Sequence[dict[str, Any]],
        *,
        eligibility_fn: Callable[[dict[str, Any]], tuple[bool, str]] | None = None,
        include_unreviewed: bool = False,
        include_lessons: bool = False,
    ) -> bool:
        return self.fts5.ensure_built(
            rows,
            eligibility_fn=eligibility_fn,
            include_unreviewed=include_unreviewed,
            include_lessons=include_lessons,
        )

    def retrieve(
        self,
        query: str,
        *,
        query_vec: Sequence[float] | None = None,
        dense_hits: Sequence[dict[str, Any]] = (),
        limit: int = 5,
    ) -> dict[str, Any]:
        """Execute Stage 1 (Eligible ExactNumPy + FTS5 Convex Saturation) + Stage 2 (Joint Conformal).

        Uses the frozen `self.spec.retrieval_pool_limit` and `self.spec.candidate_pool_size`
        so candidate generation matches the calibrated conformal universe identically.
        """
        if self.respect_env_switch and not enabled_by_env():
            return {"status": "disabled", "fast_path": False, "contexts": []}

        # Fail-closed if no eligible rows have been synced
        allowed_docs = self.fts5.allowed_source_docs
        allowed_cids = self.fts5.allowed_context_ids
        allowed_map = self.fts5.allowed_cid_to_doc
        if not allowed_docs or not allowed_map:
            return {
                "status": "abstained",
                "fast_path": False,
                "contexts": [],
                "pool_size": 0,
                "hydration_stats": {"hydrated": 0, "missing_vector": 0},
            }

        frozen_pool = int(self.spec.retrieval_pool_limit)
        effective_dense = (
            self.vector_store.search(
                query_vec,
                limit=frozen_pool,
                allowed_source_docs=allowed_docs,
                allowed_context_ids=allowed_cids,
                allowed_cid_to_doc=allowed_map,
            )
            if (self.vector_store is not None and query_vec is not None)
            else list(dense_hits)[:frozen_pool]
        )
        fts5_hits = self.fts5.search(query, limit=frozen_pool)
        fused = convex_saturation_fuse(
            dense_hits=effective_dense,
            fts5_hits=fts5_hits,
            vector_store=self.vector_store,
            query_vec=query_vec,
            w_dense=self.spec.w_dense,
            fts5_k=self.spec.fts5_k,
            allowed_source_docs=allowed_docs,
            allowed_context_ids=allowed_cids,
            allowed_cid_to_doc=allowed_map,
        )
        admitted = convex_conformal_admit(
            fused,
            query=query,
            fts5_index=self.fts5,
            spec=self.spec,
            limit=limit,
        )
        hydrated_cnt = sum(1 for c in fused if c.get("dense_hydrated"))
        missing_vec_cnt = len(fused) - hydrated_cnt
        return {
            "status": "ok" if admitted else "abstained",
            "fast_path": False,
            "contexts": admitted,
            "pool_size": len(fused),
            "hydration_stats": {
                "hydrated": hydrated_cnt,
                "missing_vector": missing_vec_cnt,
            },
        }
