#!/usr/bin/env python3
"""Unit and falsifiable contract tests for recall_fts5_conformal.py (zero external ML deps)."""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import recall_fts5_conformal as rfc  # noqa: E402


SAMPLE_ROWS = [
    {
        "context_id": "ctx-1#a",
        "source_document": "<workspace>/penta-agent/shared-references/lecciones-por-dominio.md",
        "source_hash": "h1",
        "source_type": "workspace_markdown_direct",
        "context_kind": "decision",
        "curation_status": "auto-curated",
        "title": "Playwright local browsers path",
        "summary": "PLAYWRIGHT_BROWSERS_PATH apunta a ms-playwright en el host sin Docker.",
        "decision": "Usar launcher local PLAYWRIGHT_LOCAL en host.",
        "outcome": "Smoke verde en 1.3s.",
    },
    {
        "context_id": "ctx-1#b",
        "source_document": "<workspace>/penta-agent/shared-references/lecciones-por-dominio.md",
        "source_hash": "h1b",
        "source_type": "workspace_markdown_direct",
        "context_kind": "decision",
        "curation_status": "auto-curated",
        "title": "Aliases zsh peligrosos",
        "summary": "cp mv rm tienen alias -i en zsh; usar command mv -f en scripts.",
        "decision": "Siempre command mv -f.",
        "outcome": "Cero cuelgues sin TTY.",
    },
    {
        "context_id": "ctx-2",
        "source_document": "<workspace>/archivo/handoffs/2026-10-11_HANDOFF_catastro.md",
        "source_hash": "h2",
        "source_type": "markdown_handoff",
        "context_kind": "handoff",
        "curation_status": "auto-curated",
        "title": "Auditoria catastro SII sesgo latitud",
        "summary": "El area tabular de catastral presenta sesgo por proyeccion Mercator creciente hacia el sur.",
        "decision": "Medir sobre poligonos UTM nativos del SII.",
        "outcome": "Residuo mediano 0.42%.",
    },
    {
        "context_id": "ctx-echo",
        "source_document": "<workspace>/penta-agent/memory/echo.md",
        "source_hash": "h_echo",
        "source_type": "event_echo",
        "context_kind": "decision",
        "curation_status": "event_echo",
        "title": "Event echo secret test",
        "summary": "PLAYWRIGHT_BROWSERS_PATH echo row that must never be indexed.",
        "decision": "",
        "outcome": "",
    },
]


def test_eligibility_filter_and_content_fingerprint_invalidation():
    rows_with_secret = list(SAMPLE_ROWS) + [
        {
            "context_id": "ctx-secret",
            "source_document": "<workspace>/penta-agent/memory/secret.md",
            "source_hash": "hs",
            "context_kind": "decision",
            "curation_status": "secret_rejected",
            "title": "Secret rejected row",
            "summary": "Must never be indexed even without custom eligibility_fn.",
            "decision": "",
            "outcome": "",
        }
    ]
    idx = rfc.FTS5LexicalIndex()
    assert idx.ensure_built(rows_with_secret) is True
    # Both event_echo AND secret_rejected must be excluded (only 2 unique docs from 3 eligible rows)
    assert idx.doc_count == 2
    assert "ctx-echo" not in idx.allowed_context_ids
    assert "ctx-secret" not in idx.allowed_context_ids
    # Identical rows hit cache
    assert idx.ensure_built(rows_with_secret) is False
    # Modifying title while keeping identical source_hash MUST trigger rebuild (no stale cache!)
    mutated = [dict(r) for r in rows_with_secret]
    mutated[2]["title"] = "Titulo actualizado catastro SII"
    assert idx.ensure_built(mutated) is True


def test_fts5_bm25_title_weight_actually_applies_to_title_column():
    # Two docs with identical token count: doc_title has token in title, doc_body only in body
    rows = [
        {
            "context_id": "c1",
            "source_document": "doc_body.md",
            "source_hash": "1",
            "context_kind": "decision",
            "curation_status": "auto-curated",
            "title": "nota general",
            "summary": "arquitectura xqzwv99 detallada",
            "decision": "",
            "outcome": "",
        },
        {
            "context_id": "c2",
            "source_document": "doc_title.md",
            "source_hash": "2",
            "context_kind": "decision",
            "curation_status": "auto-curated",
            "title": "xqzwv99 guia",
            "summary": "nota general detallada",
            "decision": "",
            "outcome": "",
        },
    ]
    idx = rfc.FTS5LexicalIndex(title_weight=5.0, body_weight=1.0)
    idx.ensure_built(rows)
    hits = idx.search("xqzwv99", limit=5)
    assert len(hits) == 2
    assert hits[0]["source_document"] == "doc_title.md"
    assert hits[0]["fts5_bm25"] > hits[1]["fts5_bm25"]


def test_fts5_parent_dedup_happens_before_limit_cutoff():
    # 40 chunks of doc_a + 1 chunk of doc_b; limit=2 MUST return BOTH doc_a and doc_b!
    rows = [
        {
            "context_id": f"a#{i}",
            "source_document": "doc_a.md",
            "source_hash": f"ha{i}",
            "context_kind": "decision",
            "curation_status": "auto-curated",
            "title": f"zebra_token chunk {i}",
            "summary": "zebra_token repetido",
            "decision": "",
            "outcome": "",
        }
        for i in range(40)
    ] + [
        {
            "context_id": "b#1",
            "source_document": "doc_b.md",
            "source_hash": "hb1",
            "context_kind": "decision",
            "curation_status": "auto-curated",
            "title": "otro tema",
            "summary": "menciona zebra_token una vez",
            "decision": "",
            "outcome": "",
        }
    ]
    idx = rfc.FTS5LexicalIndex()
    idx.ensure_built(rows)
    hits = idx.search("zebra_token", limit=2)
    assert {h["source_document"] for h in hits} == {"doc_a.md", "doc_b.md"}


def test_exact_numpy_parent_aggregation_before_limit_and_validation():
    # 60 chunks of doc_a (cosine=1.0) + 1 chunk of doc_b (cosine=0.6) -> limit=2 MUST return BOTH!
    doc_ids = ["doc_a"] * 60 + ["doc_b"]
    vecs = [[1.0, 0.0]] * 60 + [[0.6, 0.8]]
    store = rfc.ExactNumpyVectorStore(doc_ids, vecs)
    res = store.search([1.0, 0.0], limit=2)
    assert [r["source_document"] for r in res] == ["doc_a", "doc_b"]
    assert math.isclose(res[0]["dense_cos"], 1.0, abs_tol=1e-5)
    assert math.isclose(res[1]["dense_cos"], 0.6, abs_tol=1e-5)

    # Validation rejects zero vector, NaN, and wrong query dimension
    with pytest.raises(ValueError):
        rfc.ExactNumpyVectorStore(["d"], [[0.0, 0.0]])
    with pytest.raises(ValueError):
        rfc.ExactNumpyVectorStore(["d"], [[float("nan"), 1.0]])
    with pytest.raises(ValueError):
        store.search([1.0, 0.0, 0.0], limit=2)

    # Large finite vector [1e30, 1e30] MUST NOT overflow float32 norm to zero (computed in float64)
    big_store = rfc.ExactNumpyVectorStore(["big.md"], [[1e30, 1e30]], context_ids=["big#1"])
    big_hits = big_store.search([1e30, 1e30], limit=1)
    assert len(big_hits) == 1
    assert math.isclose(big_hits[0]["dense_cos"], 1.0, abs_tol=1e-5)


def test_exact_identifier_hit_uses_word_boundaries():
    idx = rfc.FTS5LexicalIndex()
    idx.ensure_built(
        [
            {
                "context_id": "c1",
                "source_document": "notes.md",
                "source_hash": "h1",
                "context_kind": "decision",
                "curation_status": "auto-curated",
                "title": "config",
                "summary": "Usa PLAYWRIGHT_BROWSERS_PATH_EXTRA en vez de la ruta base.",
                "decision": "",
                "outcome": "",
            }
        ]
    )
    # Must NOT match prefix inside PLAYWRIGHT_BROWSERS_PATH_EXTRA
    assert idx.exact_identifier_hit("PLAYWRIGHT_BROWSERS_PATH", "notes.md") == 0.0
    assert idx.exact_identifier_hit("PLAYWRIGHT_BROWSERS_PATH_EXTRA", "notes.md") == 1.0


def test_conformal_quantile_returns_inf_when_sample_too_small_and_handles_ties():
    # n=14, alpha=0.05 -> ceil(15 * 0.95) = 15 > 14 -> MUST return +inf (cannot guarantee 95%!)
    assert math.isinf(rfc.conformal_quantile([i / 20.0 for i in range(14)], alpha=0.05))
    # n=19, alpha=0.05 -> ceil(20 * 0.95) = 19 == n -> exact max element
    scores19 = [i / 20.0 for i in range(1, 20)]
    assert math.isclose(rfc.conformal_quantile(scores19, alpha=0.05), 19.0 / 20.0, rel_tol=1e-9)
    # Ties: strict `score > q` ensures tied calibration values are NOT admitted
    q_tie = rfc.conformal_quantile([0.5] * 19, alpha=0.05)
    assert q_tie == 0.5
    assert not (0.5 > q_tie)


def test_joint_bonferroni_conformal_cannot_be_bypassed_by_branch_a():
    # With only 10 negatives and alpha=0.05 (alpha_a=alpha_b=0.025), BOTH quantiles MUST be +inf
    spec = rfc.calibrate_joint_bonferroni_conformal(
        [0.45] * 10, [0.48] * 10, alpha=0.05
    )
    assert math.isinf(spec.tau_dense_branch_a_default)
    assert math.isinf(spec.tau_convex_branch_b)
    # Even dense_cos=0.99 MUST NOT bypass Branch A when tau_dense=+inf!
    idx = rfc.FTS5LexicalIndex()
    idx.ensure_built(SAMPLE_ROWS)
    admitted = rfc.convex_conformal_admit(
        [{"source_document": "doc.md", "dense_cos": 0.99, "fts5_bm25": 20.0, "convex_score": 0.95}],
        query="PLAYWRIGHT_BROWSERS_PATH",
        fts5_index=idx,
        spec=spec,
    )
    assert admitted == []

    # Round-trip JSON with Infinity preserved
    spec_rt = rfc.JointConformalSpec.from_json(spec.to_json())
    assert math.isinf(spec_rt.tau_dense_branch_a_default)


def test_convex_saturation_validation_and_complete_hydration():
    # Invalid hyperparameters and NaN scores must fail fast
    with pytest.raises(ValueError):
        rfc.convex_saturation_fuse(dense_hits=[], fts5_hits=[], w_dense=1.5)
    with pytest.raises(ValueError):
        rfc.convex_saturation_fuse(dense_hits=[], fts5_hits=[], fts5_k=0.0)
    with pytest.raises(ValueError):
        rfc.convex_saturation_fuse(
            dense_hits=[{"source_document": "a", "dense_cos": float("nan")}], fts5_hits=[]
        )

    # Complete hydration beyond 40 FTS5-only docs (50 docs, zero silent truncation!) + missing vector observable
    doc_ids = [f"doc_{i}.md" for i in range(50)]
    vecs = [[0.5, math.sqrt(0.75)] for _ in range(50)]
    store = rfc.ExactNumpyVectorStore(doc_ids, vecs)
    fts_hits = [{"source_document": f"doc_{i}.md", "fts5_bm25": 8.0} for i in range(50)] + [
        {"source_document": "doc_missing_vec.md", "fts5_bm25": 7.0}
    ]
    fused = rfc.convex_saturation_fuse(
        dense_hits=[], fts5_hits=fts_hits, vector_store=store, query_vec=[1.0, 0.0], w_dense=0.68, fts5_k=8.0
    )
    assert len(fused) == 51
    by_sd = {x["source_document"]: x for x in fused}
    assert all(
        by_sd[f"doc_{i}.md"]["dense_hydrated"] is True
        and math.isclose(by_sd[f"doc_{i}.md"]["dense_cos"], 0.5, abs_tol=1e-4)
        for i in range(50)
    )
    assert by_sd["doc_missing_vec.md"]["dense_hydrated"] is False
    assert by_sd["doc_missing_vec.md"]["dense_cos"] == 0.0


def test_engine_kill_switch_fail_closed_default_and_revoked_doc_isolation(monkeypatch):
    monkeypatch.delenv("PENTA_RECALL_FTS5_CONFORMAL", raising=False)
    assert rfc.enabled_by_env() is False

    # Default uncalibrated JointConformalSpec() MUST be fail-closed (+inf on BOTH branches)
    default_spec = rfc.JointConformalSpec()
    assert math.isinf(default_spec.tau_dense_branch_a_default)
    assert math.isinf(default_spec.tau_dense_branch_a_handoff)
    assert math.isinf(default_spec.tau_convex_branch_b)

    eng_default = rfc.RecallFTS5ConformalEngine(default_spec, respect_env_switch=True)
    eng_default.sync_rows(SAMPLE_ROWS)
    res_off = eng_default.retrieve("PLAYWRIGHT_BROWSERS_PATH")
    assert res_off["status"] == "disabled" and res_off["contexts"] == []

    monkeypatch.setenv("PENTA_RECALL_FTS5_CONFORMAL", "on")
    assert rfc.enabled_by_env() is True
    # Even when enabled, uncalibrated default spec MUST abstain (fail-closed, NO fast-path bypass!)
    res_uncal = eng_default.retrieve(
        "PLAYWRIGHT_BROWSERS_PATH",
        dense_hits=[
            {
                "context_id": "ctx-1#a",
                "source_document": "penta-agent/shared-references/lecciones-por-dominio.md",
                "dense_cos": 0.99,
            }
        ],
    )
    assert res_uncal["status"] == "abstained" and res_uncal["contexts"] == [] and res_uncal["fast_path"] is False

    # Calibrated finite spec (n=40 negatives at alpha=0.05) admits authorized docs ONLY and blocks revoked.md
    cal_spec = rfc.calibrate_joint_bonferroni_conformal(
        [0.45] * 40, [0.46] * 40, alpha=0.05, candidate_pool_size=25
    )
    vec_store = rfc.ExactNumpyVectorStore(
        [
            "penta-agent/shared-references/lecciones-por-dominio.md",
            "revoked.md",
        ],
        [[1.0, 0.0], [1.0, 0.0]],
        context_ids=["ctx-1#a", "ctx-revoked"],
    )
    eng = rfc.RecallFTS5ConformalEngine(cal_spec, vector_store=vec_store, respect_env_switch=True)
    eng.sync_rows(SAMPLE_ROWS)  # revoked.md is NOT in SAMPLE_ROWS

    # Test 1: revoked.md in vector_store MUST be filtered out before scoring
    res_vec = eng.retrieve("PLAYWRIGHT_BROWSERS_PATH", query_vec=[1.0, 0.0], limit=5)
    assert res_vec["status"] == "ok"
    assert [c["source_document"] for c in res_vec["contexts"]] == [
        "penta-agent/shared-references/lecciones-por-dominio.md"
    ]

    # Test 2: revoked.md injected via external dense_hits MUST ALSO be blocked
    eng_ext = rfc.RecallFTS5ConformalEngine(cal_spec, vector_store=None, respect_env_switch=True)
    eng_ext.sync_rows(SAMPLE_ROWS)
    res_ext = eng_ext.retrieve(
        "PLAYWRIGHT_BROWSERS_PATH",
        dense_hits=[
            {"context_id": "ctx-revoked", "source_document": "revoked.md", "dense_cos": 0.99},
            {
                "context_id": "ctx-1#a",
                "source_document": "penta-agent/shared-references/lecciones-por-dominio.md",
                "dense_cos": 0.65,
            },
        ],
        limit=5,
    )
    assert res_ext["status"] == "ok"
    assert [c["source_document"] for c in res_ext["contexts"]] == [
        "penta-agent/shared-references/lecciones-por-dominio.md"
    ]

    # Test 3: strict (cid, source_document) pair validation — a revoked chunk CANNOT piggyback onto an authorized doc!
    res_piggyback = eng_ext.retrieve(
        "PLAYWRIGHT_BROWSERS_PATH",
        dense_hits=[
            {
                "context_id": "ctx-revoked",
                "context_ids": ["ctx-revoked", "ctx-1#a"],
                "source_document": "penta-agent/shared-references/lecciones-por-dominio.md",
                "dense_cos": 0.99,
            },
            {
                # Cross-doc mismatch: authorized cid from doc2 paired with doc1
                "context_id": "ctx-2",
                "source_document": "penta-agent/shared-references/lecciones-por-dominio.md",
                "dense_cos": 0.99,
            },
            {
                # External hit without any dense score MUST NOT be marked dense_hydrated=True
                "context_id": "ctx-1#a",
                "source_document": "penta-agent/shared-references/lecciones-por-dominio.md",
            },
        ],
        limit=5,
    )
    assert res_piggyback["status"] == "abstained" and res_piggyback["contexts"] == []
    assert res_piggyback["hydration_stats"]["hydrated"] == 0
    assert res_piggyback["hydration_stats"]["missing_vector"] >= 1

    # Test 3b: revoked chunk inside nested payload.context_ids MUST ALSO be rejected
    res_nested_piggy = eng_ext.retrieve(
        "PLAYWRIGHT_BROWSERS_PATH",
        dense_hits=[
            {
                "payload": {
                    "context_id": "ctx-1#a",
                    "context_ids": ["ctx-1#a", "ctx-revoked"],
                    "source_document": "penta-agent/shared-references/lecciones-por-dominio.md",
                },
                "dense_cos": 1.0,
            }
        ],
        limit=5,
    )
    assert res_nested_piggy["status"] == "abstained" and res_nested_piggy["contexts"] == []

    # Test 3c: external dense_hits MUST be capped at frozen spec.retrieval_pool_limit
    tiny_pool_spec = rfc.calibrate_joint_bonferroni_conformal(
        [0.45] * 40, [0.46] * 40, alpha=0.05, retrieval_pool_limit=1, candidate_pool_size=25
    )
    eng_tiny = rfc.RecallFTS5ConformalEngine(tiny_pool_spec, vector_store=None, respect_env_switch=False)
    eng_tiny.sync_rows(SAMPLE_ROWS)
    res_tiny = eng_tiny.retrieve(
        "unrelated query",
        dense_hits=[
            {
                "context_id": "ctx-2",
                "source_document": "archivo/handoffs/2026-10-11_HANDOFF_catastro.md",
                "dense_cos": 0.10,
            },
            {
                "context_id": "ctx-1#a",
                "source_document": "penta-agent/shared-references/lecciones-por-dominio.md",
                "dense_cos": 0.99,
            },
        ],
        limit=5,
    )
    assert res_tiny["status"] == "abstained" and res_tiny["contexts"] == []

    # Test 4: ExactNumpyVectorStore blocks cross-doc (cid, doc) mismatch BEFORE matmul
    spoof_store = rfc.ExactNumpyVectorStore(
        ["penta-agent/shared-references/lecciones-por-dominio.md"],
        [[1.0, 0.0]],
        context_ids=["ctx-2"],  # ctx-2 belongs to archivo/handoffs/..., NOT lecciones-por-dominio.md!
    )
    assert (
        spoof_store.search(
            [1.0, 0.0],
            limit=5,
            allowed_cid_to_doc=eng.fts5.allowed_cid_to_doc,
        )
        == []
    )

    # Test 5: after revoking all rows via sync_rows([]), engine fails closed even with vector_store present
    eng.sync_rows([])
    res_revoked_all = eng.retrieve("PLAYWRIGHT_BROWSERS_PATH", query_vec=[1.0, 0.0], limit=5)
    assert res_revoked_all["status"] == "abstained" and res_revoked_all["contexts"] == []


def test_convex_conformal_admit_enforces_frozen_candidate_pool_size():
    cal_spec = rfc.calibrate_joint_bonferroni_conformal(
        [0.45] * 40, [0.46] * 40, alpha=0.05, candidate_pool_size=2
    )
    idx = rfc.FTS5LexicalIndex()
    idx.ensure_built(SAMPLE_ROWS)
    # Candidate at index 2 (3rd item) has dense_cos=0.99, but frozen candidate_pool_size=2 MUST NOT inspect it
    cands = [
        {"source_document": "d1.md", "dense_cos": 0.1, "fts5_bm25": 0.0, "convex_score": 0.068},
        {"source_document": "d2.md", "dense_cos": 0.1, "fts5_bm25": 0.0, "convex_score": 0.068},
        {"source_document": "d3.md", "dense_cos": 0.99, "fts5_bm25": 10.0, "convex_score": 0.95},
    ]
    admitted = rfc.convex_conformal_admit(cands, query="test", fts5_index=idx, spec=cal_spec, limit=10)
    assert admitted == []
