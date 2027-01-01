"""Tests falsados para penta-agent/scripts/closeout_tree_guard.py (E3.1 / C1).

Cada test nombra una falla concreta (rúbrica 7-10) y afirma conductas externas
sin dependencias espejo con la implementación.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "closeout_tree_guard.py"


def _run_guard(*args: str, env_override: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("PENTA_CLOSEOUT_GUARD", None)
    if env_override:
        env.update(env_override)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )


def _write_json(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def test_accepts_all_three_typed_terminal_states_and_emits_zero_open_cords(tmp_path: Path) -> None:
    """Falla 10/10: aceptar únicamente árboles cerrados en [x], [-] o [#] con evidencia completa."""
    tree = _write_json(
        tmp_path / "closed.json",
        {
            "schema_version": 1,
            "title": "Árbol completo v3.3",
            "nodes": [
                {
                    "id": "A",
                    "title": "Implementación verificada",
                    "status": "verified_green",
                    "deps": [],
                    "verification": {"kind": "test", "ref": "test:pytest#12/12"},
                },
                {
                    "id": "B",
                    "title": "Rama falsada",
                    "status": "falsified_discarded",
                    "deps": ["A"],
                    "reason": "Hipótesis refutada en fixture",
                    "discard_ref": "receipts/b_falsified.txt",
                },
                {
                    "id": "C",
                    "title": "Rama diferida por ventana S14",
                    "status": "deferred_governed",
                    "deps": ["A"],
                    "unblock": "2027-01-04 tras cierre S14",
                    "owner": "tridente",
                    "approval_ref": "d1",
                },
            ],
        },
    )
    proc = _run_guard("--tree", str(tree), "--json")
    assert proc.returncode == 0, proc.stderr + proc.stdout
    data = json.loads(proc.stdout)
    assert data["status"] == "PASS"
    assert data["open_cords"] == []
    assert data["counts"] == {
        "verified_green": 1,
        "falsified_discarded": 1,
        "deferred_governed": 1,
        "open": 0,
    }
    assert isinstance(data["guard_ms"], (int, float))
    assert data["guard_ms"] < 150.0


@pytest.mark.parametrize(
    "case_name,payload,expected_issue",
    [
        (
            "open_active_node",
            {
                "title": "Open",
                "nodes": [{"id": "N1", "title": "Pendiente", "status": "active", "deps": []}],
            },
            "open_cord",
        ),
        (
            "done_without_verification_receipt",
            {
                "title": "Unverified",
                "nodes": [{"id": "N1", "title": "Sin recibo", "status": "verified_green", "deps": []}],
            },
            "missing_verification",
        ),
        (
            "discarded_without_reason",
            {
                "title": "NoReason",
                "nodes": [{"id": "N1", "title": "Descartada", "status": "falsified_discarded", "deps": []}],
            },
            "missing_reason",
        ),
        (
            "deferred_without_unblock_or_owner",
            {
                "title": "NoUnblock",
                "nodes": [{"id": "N1", "title": "Diferida", "status": "deferred_governed", "deps": []}],
            },
            "missing_unblock",
        ),
        (
            "empty_dag",
            {"title": "Empty", "nodes": []},
            "empty_dag",
        ),
        (
            "duplicate_node_id",
            {
                "title": "Dup",
                "nodes": [
                    {"id": "N1", "title": "Uno", "status": "verified_green", "deps": [], "verification": {"kind": "test", "ref": "test:unit#0"}},
                    {"id": "N1", "title": "Dos", "status": "verified_green", "deps": [], "verification": {"kind": "test", "ref": "test:unit#0"}},
                ],
            },
            "duplicate_id",
        ),
        (
            "unknown_dependency",
            {
                "title": "MissingDep",
                "nodes": [
                    {"id": "N1", "title": "Uno", "status": "verified_green", "deps": ["GHOST"], "verification": {"kind": "test", "ref": "test:unit#0"}},
                ],
            },
            "unknown_dependency",
        ),
        (
            "self_cycle",
            {
                "title": "SelfCycle",
                "nodes": [
                    {"id": "N1", "title": "Self", "status": "verified_green", "deps": ["N1"], "verification": {"kind": "test", "ref": "test:unit#0"}},
                ],
            },
            "cycle_detected",
        ),
        (
            "indirect_cycle",
            {
                "title": "Cycle",
                "nodes": [
                    {"id": "A", "title": "A", "status": "verified_green", "deps": ["C"], "verification": {"kind": "test", "ref": "test:unit#0"}},
                    {"id": "B", "title": "B", "status": "verified_green", "deps": ["A"], "verification": {"kind": "test", "ref": "test:unit#0"}},
                    {"id": "C", "title": "C", "status": "verified_green", "deps": ["B"], "verification": {"kind": "test", "ref": "test:unit#0"}},
                ],
            },
            "cycle_detected",
        ),
        (
            "vacuous_verification_ref_g4",
            {
                "title": "VacuousRef",
                "nodes": [
                    {"id": "A", "title": "A", "status": "verified_green", "deps": [], "verification": {"kind": "test", "ref": "confia en mi"}},
                ],
            },
            "invalid_verification_ref",
        ),
        (
            "failing_exit_code_in_cmd_ref",
            {
                "title": "FailCmdRef",
                "nodes": [
                    {"id": "A", "title": "A", "status": "verified_green", "deps": [], "verification": {"kind": "command", "ref": "cmd:false#1"}},
                ],
            },
            "invalid_verification_ref",
        ),
        (
            "failing_test_ref",
            {
                "title": "FailTestRef",
                "nodes": [
                    {"id": "A", "title": "A", "status": "verified_green", "deps": [], "verification": {"kind": "test", "ref": "test:pytest#FAILED"}},
                ],
            },
            "invalid_verification_ref",
        ),
        (
            "verified_depends_on_deferred_g4",
            {
                "title": "BadDepState",
                "nodes": [
                    {"id": "A", "title": "Blocked", "status": "deferred_governed", "deps": [], "unblock": "dato externo", "owner": "humano"},
                    {"id": "B", "title": "Done", "status": "verified_green", "deps": ["A"], "verification": {"kind": "test", "ref": "cmd:pytest -q#0"}},
                ],
            },
            "invalid_dependency_state",
        ),
    ],
)
def test_rejects_invalid_closeout_trees(
    tmp_path: Path, case_name: str, payload: dict, expected_issue: str
) -> None:
    """Falla 9-10/10: cada violación estructural o cabo sin cierre debe retornar exit != 0 y código de falla."""
    tree = _write_json(tmp_path / f"{case_name}.json", payload)
    proc = _run_guard("--tree", str(tree), "--json")
    assert proc.returncode == 1, f"{case_name}: expected exit 1, got {proc.returncode}: {proc.stdout} {proc.stderr}"
    data = json.loads(proc.stdout)
    assert data["status"] == "FAIL"
    issue_codes = {item["code"] for item in data["issues"]}
    assert expected_issue in issue_codes, f"{case_name}: expected {expected_issue} in {issue_codes}"


def test_strict_git_rejects_dirty_untracked_and_passes_when_clean(tmp_path: Path) -> None:
    """Falla 9/10: --strict-git detecta archivos untracked/unstaged/staged fuera de allowed_dirty_globs."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "clean.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "clean.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    tree = _write_json(
        tmp_path / "closed.json",
        {
            "title": "GitCheck",
            "nodes": [
                {
                    "id": "A",
                    "title": "OK",
                    "status": "verified_green",
                    "deps": [],
                    "verification": {"kind": "test", "ref": "cmd:pytest -q#0"},
                }
            ],
        },
    )

    # Limpio -> PASS
    clean_proc = _run_guard("--tree", str(tree), "--git-repo", str(repo), "--strict-git", "--json")
    assert clean_proc.returncode == 0, clean_proc.stdout + clean_proc.stderr

    # Untracked -> FAIL
    (repo / "leftover.tmp").write_text("dirty\n", encoding="utf-8")
    dirty_proc = _run_guard("--tree", str(tree), "--git-repo", str(repo), "--strict-git", "--json")
    assert dirty_proc.returncode == 1
    dirty_data = json.loads(dirty_proc.stdout)
    assert any(i["code"] == "git_dirty" for i in dirty_data["issues"])
    assert "leftover.tmp" in dirty_data["git_dirty_paths"]

    # Permitido por allowed_dirty_globs -> PASS
    allow_proc = _run_guard(
        "--tree", str(tree), "--git-repo", str(repo), "--strict-git",
        "--allow-dirty-glob", "*.tmp", "--json",
    )
    assert allow_proc.returncode == 0, allow_proc.stdout + allow_proc.stderr


def test_env_bypass_rollback_returns_zero_without_blocking(tmp_path: Path) -> None:
    """Falla 9/10: rollback PENTA_CLOSEOUT_GUARD=off desactiva el bloqueo en 1 paso."""
    bad_tree = _write_json(
        tmp_path / "bad.json",
        {"title": "Open", "nodes": [{"id": "N1", "title": "Abierto", "status": "pending", "deps": []}]},
    )
    proc = _run_guard("--tree", str(bad_tree), "--json", env_override={"PENTA_CLOSEOUT_GUARD": "off"})
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["status"] == "BYPASSED"


def test_from_plan_board_maps_v2_items_and_rejects_unverified_done(tmp_path: Path) -> None:
    """Falla 8/10: convertir board JSON v2 (done/dropped/blocked/active) sin falsos verdes."""
    board = _write_json(
        tmp_path / "board.json",
        {
            "planId": "pb-test-1",
            "rev": 2,
            "board": {
                "version": 2,
                "plan": {"title": "Plan Board Demo"},
                "items": [
                    {
                        "id": "E1",
                        "step": "Paso verificado",
                        "status": "done",
                        "deps": [],
                        "verification": {"kind": "test", "ref": "test:pytest#0"},
                    },
                    {
                        "id": "E2",
                        "step": "Paso descartado",
                        "status": "dropped",
                        "deps": ["E1"],
                        "reason": "Hipótesis refutada",
                    },
                    {
                        "id": "E3",
                        "step": "Paso diferido por S14",
                        "status": "blocked",
                        "deps": ["E1"],
                        "blocker": {"kind": "gate", "unblock": "2027-01-04"},
                    },
                ],
            },
        },
    )
    proc = _run_guard("--from-plan-board", str(board), "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    assert data["counts"] == {
        "verified_green": 1,
        "falsified_discarded": 1,
        "deferred_governed": 1,
        "open": 0,
    }


def test_d2_and_svg_export_escapes_quotes_unicode_and_forbids_foreign_object(tmp_path: Path) -> None:
    """Falla 8/10: D2 escapa comillas/Unicode y el SVG renderizado carece de foreignObject."""
    tree = _write_json(
        tmp_path / "unicode.json",
        {
            "title": 'Cierre "v3.3" — Ñandú & Elefante',
            "nodes": [
                {
                    "id": "N1",
                    "title": 'Base "limpia" <sin> ruptura',
                    "status": "verified_green",
                    "deps": [],
                    "verification": {"kind": "command", "ref": "cmd:git tag v3.2.1#0"},
                },
                {
                    "id": "N2",
                    "title": "Rama descartada: Ebbinghaus",
                    "status": "falsified_discarded",
                    "deps": ["N1"],
                    "reason": "RATIONALE.md append-only",
                },
                {
                    "id": "N3",
                    "title": "Ola 3B diferida (S14)",
                    "status": "deferred_governed",
                    "deps": ["N1"],
                    "unblock": "2027-01-04",
                    "owner": "humano",
                },
            ],
        },
    )
    d2_out = tmp_path / "closeout.d2"
    svg_out = tmp_path / "closeout.svg"
    args = ["--tree", str(tree), "--d2-out", str(d2_out), "--json"]
    d2_bin = shutil.which("d2") or (str(Path.home() / ".local/bin/d2") if (Path.home() / ".local/bin/d2").is_file() else None)
    if d2_bin:
        args.extend(["--render-svg", str(svg_out)])
    proc = _run_guard(*args)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    d2_text = d2_out.read_text(encoding="utf-8")
    assert "[x] VERIFIED" in d2_text
    assert "[-] FALSIFIED" in d2_text
    assert "[#] DEFERRED" in d2_text
    assert "|md" not in d2_text
    if d2_bin:
        svg_text = svg_out.read_text(encoding="utf-8")
        assert "<svg" in svg_text
        assert "foreignObject" not in svg_text
        assert 'role="img"' in svg_text


def test_latency_budget_under_150ms_on_25_node_dag(tmp_path: Path) -> None:
    """Falla 8/10: guard_ms sobre un DAG de 25 nodos debe quedar muy por debajo de 150 ms."""
    nodes = [
        {
            "id": f"N{i:02d}",
            "title": f"Nodo verificado {i}",
            "status": "verified_green",
            "deps": [f"N{i - 1:02d}"] if i > 0 else [],
            "verification": {"kind": "test", "ref": f"test:check_{i}#0"},
        }
        for i in range(25)
    ]
    tree = _write_json(tmp_path / "dag25.json", {"title": "DAG 25", "nodes": nodes})
    t0 = time.perf_counter()
    proc = _run_guard("--tree", str(tree), "--json")
    wall_ms = (time.perf_counter() - t0) * 1000.0
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(proc.stdout)
    assert data["guard_ms"] < 150.0, f"guard_ms={data['guard_ms']} >= 150"
    assert wall_ms < 500.0, f"process wall_ms={wall_ms} unexpectedly slow"
