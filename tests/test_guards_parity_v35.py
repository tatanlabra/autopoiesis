"""Regression tests for v3.5 guard fixes (G1, G2, G3 parity, G5 redaction, G6 non-UTF8)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import anti_funes_shadow as af  # noqa: E402
import closeout_tree_guard as ctg  # noqa: E402
import redaction_primitives as rp  # noqa: E402
import scan_secret_literals as ssl  # noqa: E402


def _run_scanner(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / "scan_secret_literals.py"), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_g1_fail_closed_encodings_missing_and_unreadable(tmp_path: Path) -> None:
    tok = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    line = f"token = '{tok}'\n"
    f_l1 = tmp_path / "latin1.txt"
    f_l1.write_bytes("clave año\n".encode("latin-1") + line.encode("ascii"))
    f_u16 = tmp_path / "utf16.txt"
    f_u16.write_bytes(line.encode("utf-16"))
    f_unr = tmp_path / "unreadable.txt"
    f_unr.write_text(line, encoding="utf-8")
    os.chmod(f_unr, 0)
    try:
        assert _run_scanner(str(f_l1)).returncode == 1
        assert _run_scanner(str(f_u16)).returncode == 1
        r_unr = _run_scanner(str(f_unr))
        assert r_unr.returncode == 2 and "UNSCANNED" in r_unr.stderr
        r_miss = _run_scanner(str(tmp_path / "does-not-exist.txt"))
        assert r_miss.returncode == 2 and "UNSCANNED" in r_miss.stderr
    finally:
        os.chmod(f_unr, 0o600)


def test_g2_scans_autopoiesis_memory_and_warns_on_dist(tmp_path: Path) -> None:
    tok = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    mem = tmp_path / ".autopoiesis" / "memory"
    mem.mkdir(parents=True)
    (mem / "x.jsonl").write_text(f"token = '{tok}'\n", encoding="utf-8")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "bundle.js").write_text("console.log('ok')\n", encoding="utf-8")
    r = _run_scanner(str(tmp_path))
    assert r.returncode == 1
    assert "dist=1" in r.stderr


def test_g3_scanner_redactor_parity_for_all_shared_token_classes(tmp_path: Path) -> None:
    samples = {
        "github_oauth": "gh" + "o_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
        "github_pat": "github" + "_pat_" + "11ABCDEFG0abcdefghijkl_" + "Zx9" * 19,
        "aws_sts": "AS" + "IA" + "QWERTYUIOPASDFGH",
        "jwt": "eyJ" + "hbGciOiJIUzI1NiJ9." + "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0." + "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
        "db_url": "post" + "gres://admin:" + "SuperSecret99" + "@db.example.com:5432/prod",
    }
    for name, val in samples.items():
        p = tmp_path / f"{name}.txt"
        p.write_text(f"v {val}\n", encoding="utf-8")
        assert _run_scanner(str(p)).returncode == 1, f"scanner missed {name}"
        redacted = rp.redact_strict(f"v {val}")
        assert val not in redacted, f"redactor missed {name}: {redacted}"
    assert len(rp.SHARED_TOKEN_PATTERNS) >= 10
    assert ssl.HIGH_PRECISION_TOKEN_RES["jwt_token"].pattern == rp.JWT_RE.pattern


def test_g5_redaction_preserves_ls_print_redacts_env_suffix_and_keeps_valid_json() -> None:
    assert rp.redact_strict("ls -print && find . -print") == "ls -print && find . -print"
    assert rp.redact_strict("curl -proxy http://proxy.example:8080 https://example.org") == "curl -proxy http://proxy.example:8080 https://example.org"
    assert "SuperSecret" not in rp.redact_strict("mysql -uadmin -pSuperSecret123 db")

    env_out = rp.redact_strict("export DB_PASSWORD_PROD=MySecretVal99")
    assert "MySecretVal99" not in env_out

    raw_json = json.dumps({"password": "valor con espacio", "ok": True})
    redacted_json = rp.redact_strict(raw_json)
    assert "valor con espacio" not in redacted_json
    parsed = json.loads(redacted_json)
    assert parsed["password"] == "[REDACTED]"
    assert parsed["ok"] is True


def test_codex_hardening_nul_binary_dollar_db_pwd_and_record_diagnose_roundtrip(tmp_path: Path) -> None:
    import model_self_diagnosis as msd  # noqa: E402

    # NUL + invalid UTF-8 + GitHub token MUST NOT exit 0
    tok = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    bin_tok = tmp_path / "blob_with_token.dat"
    bin_tok.write_bytes(b"\xff\xfe\x00\x00" + tok.encode("ascii"))
    # Test non-BOM invalid UTF-8 + NUL + token
    bin_tok2 = tmp_path / "blob_nul_token.dat"
    bin_tok2.write_bytes(b"\x80\x00\xff" + tok.encode("ascii"))
    assert _run_scanner(str(bin_tok2)).returncode == 1

    # DB URL password containing '$' must still be caught
    db_dollar = tmp_path / "db_dollar.txt"
    db_dollar.write_text("post" + "gres://admin:Sup$rSecr3t99@example.com:5432/prod\n", encoding="utf-8")
    assert _run_scanner(str(db_dollar)).returncode == 1

    # model_self_diagnosis.record rows must be accepted by diagnose()
    perf = tmp_path / "perf.jsonl"
    for c in range(3):
        for i in range(4):
            msd.record_performance_row(
                perf,
                arm="claude:sonnet:medium:review",
                outcome="success",
                cluster_id=f"cl-{c}",
                evidence_ref=f"test:pytest#{i}/{i}",
                task_id=f"t-{c}-{i}",
                quality_score=0.95,
            )
    diag = msd.diagnose(perf, min_samples=10, min_clusters=3)
    assert diag["filtered_rows"]["operational_runtime"] == 12
    assert diag["overall_status"] == "SUFFICIENT"


def test_ronda2_p1_p9_p10_regressions(tmp_path: Path) -> None:
    """P1 linear speed, P9 BOM-less UTF-16 + SQLite scan, P10 metadata suffixes + mysqladmin/docker/smbclient."""
    import sqlite3
    import time

    # P1: no quadratic ReDoS on long runs
    t0 = time.perf_counter()
    rp.redact("a" * 4000)
    rp.redact_strict("-" * 2000)
    assert (time.perf_counter() - t0) < 0.25

    # P9: BOM-less UTF-16-LE and SQLite file containing secret token are caught
    tok = "gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    u16 = tmp_path / "bomless_u16.txt"
    u16.write_bytes(("x " + tok).encode("utf-16-le"))
    assert _run_scanner(str(u16)).returncode == 1

    sq = tmp_path / "shadow.sqlite3"
    conn = sqlite3.connect(str(sq))
    conn.execute("CREATE TABLE notes (body TEXT)")
    conn.execute("INSERT INTO notes VALUES (?)", (f"leaked {tok}",))
    conn.commit()
    conn.close()
    assert _run_scanner(str(sq)).returncode == 1

    # P10: non-secret metadata keys stay intact; glued -p tools redacted
    assert rp.redact("token_count=5120") == "token_count=5120"
    assert rp.redact("password_policy: strict") == "password_policy: strict"
    for cmd in (
        "mysqladmin -pSup3rS3creta ping",
        "mariadb -pSup3rS3creta db",
        "docker login -u admin -pSup3rS3creta",
        "smbclient //srv/share -pSup3rS3creta",
    ):
        assert "Sup3rS3creta" not in rp.redact_strict(cmd), cmd


def test_codex_high_regressions_guards_redaction_and_anti_funes(tmp_path: Path) -> None:
    """Codex review regressions: multi-assign scan, escaped CLI quotes, joint structured+ref validation, nested secret & string session_ids."""
    # Multi-assignment on same line (scan_secret_literals.py finditer)
    multi = tmp_path / "multi_assign.txt"
    multi.write_text('foo = "bar"; api_key = "Zq9vT7xLm2Pw88RealKey"\n', encoding="utf-8")
    assert _run_scanner(str(multi)).returncode == 1

    # CLI password with escaped quotes (redaction_primitives.py)
    esc = 'mysql -u root -p"Sup3r\\"S3creta99" mydb'
    red_esc = rp.redact_strict(esc)
    assert "Sup3r" not in red_esc and "S3creta99" not in red_esc

    # closeout_tree_guard: outcome='pass' / exitCode=0 MUST NOT bypass failing/partial ref
    assert not ctg._is_valid_verification_ref("test:suite#FAIL", verif_obj={"outcome": "pass", "ref": "test:suite#FAIL"})
    assert not ctg._is_valid_verification_ref("test:suite#1/5", verif_obj={"exitCode": 0, "ref": "test:suite#1/5"})
    assert ctg._is_valid_verification_ref("test:suite#5/5", verif_obj={"outcome": "pass", "exitCode": 0, "ref": "test:suite#5/5"})

    # anti_funes_shadow: nested metadata secret JSON & string session_ids='abc' must not promote
    db = tmp_path / "af_codex.sqlite3"
    res = af.ingest_candidates(
        db,
        [
            {
                "memory_id": "nested-sec-1",
                "kind": "decision",
                "title": "Decision limpia",
                "text": "Configurar servicio con parámetros verificados en archivo de prueba.",
                "source_ref": "docs/test.md:10",
                "discard_condition": "si falla el test",
                "meta": {"password": "Zq9vT7xLm2Pw88NestedSecret"},
            },
            {
                "memory_id": "str-sess-1",
                "kind": "decision",
                "title": "Regla limpia sin recurrencia real",
                "text": "Mantener tiempo limite estable para evitar falsos positivos en cola.",
                "source_ref": "docs/test.md:20",
                "discard_condition": "si cambia la latencia medida",
                "session_ids": "abc",
            },
        ],
    )
    by_id = {d["memory_id"]: d for d in res["decisions"]}
    assert by_id["nested-sec-1"]["decision"] == "REJECT"
    assert by_id["nested-sec-1"]["reason"] == "secret_literal_detected"
    assert by_id["str-sess-1"]["eigen_status"] == "staging_only"
