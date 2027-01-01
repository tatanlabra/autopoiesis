#!/usr/bin/env python3
"""Escáner determinista de literales secretos para penta-agent.

Implementación optimizada (Brazo B):
1. Prefiltro rápido sobre `bytes` (`raw.lower()` ASCII en C + `bytes.find()` two-way)
   para evitar `str.lower()` Unicode, `splitlines()` y millones de evaluaciones sobre
   archivos sin candidatos.
2. Bitmask por línea candidata (`spans[ls] = [le, mask]`) que ejecuta únicamente los
   regex relevantes para cada línea disparada.
3. Fast-skip en `.json` sin palabras clave ni secuencias `\\u`, recorrido directo sin
   recursión sobre escalares y caché acotada de claves (`_SECRET_KEY_CACHE`).
4. Unescape perezoso por línea candidata y validación UTF-8 diferida en archivos sin
   hallazgos.
5. Escaneo paralelo opcional con `ProcessPoolExecutor` y balanceo LPT por tamaño
   (`--workers 0` por defecto en CLI cuando hay >= 16 archivos; `--workers 1` para
   ejecución secuencial), conservando orden determinista 100 % idéntico.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any, Iterable

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
try:
    from redaction_primitives import DB_URL_PASSWORD_RE, JWT_RE, SHARED_TOKEN_PATTERNS  # type: ignore[import-not-found]
except Exception:
    JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
    DB_URL_PASSWORD_RE = re.compile(
        r"(\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqp|amqps|mssql)://[^/\s:@\"'`]{1,64}:)"
        r"([^/\s@\"'`]{4,128})(@[^\s\"'`]+)",
        re.IGNORECASE,
    )
    SHARED_TOKEN_PATTERNS = ()

ROOT = Path(__file__).resolve().parents[1]
SECRET_KEY_RE = re.compile(
    r"(^|[_-])(API[_-]?KEY|ACCESS[_-]?TOKEN|REFRESH[_-]?TOKEN|AUTH[_-]?TOKEN|"
    r"BEARER[_-]?TOKEN|TOKEN|SECRET|PASSWORD|PRIVATE[_-]?KEY)($|[_-])",
    re.IGNORECASE,
)
ASSIGNMENT_RE = re.compile(
    r"(?P<key>[A-Za-z_][A-Za-z0-9_-]*)"
    r"\s*[:=]\s*['\"]?(?P<value>[A-Za-z0-9_./+=:-]{12,})['\"]?",
)
PLACEHOLDER_RE = re.compile(
    r"(\$|<|>|\{|\}|REDACT|PLACEHOLDER|EXAMPLE|CHANGEME|__|xxx|^fixture[_-][A-Za-z0-9_-]+$|^abcdefgh1234$)",
    re.IGNORECASE,
)
DB_URL_PLACEHOLDER_RE = re.compile(
    r"^(?:pass|password|passwd|secret|changeme|example|dummy|test|placeholder|redacted|\[redacted\]|\$\{.*|<.*>)$",
    re.IGNORECASE,
)
TOKEN_PREFIX_RE = re.compile(
    r"\b(?:github_pat_[A-Za-z0-9_]{20,}|gh[opusr]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_\-\.\+/=]{16,}|sk-[A-Za-z0-9_\-\.\+/=]{16,})\b"
)
# Formas de prefijo fijo y longitud conocida (tabla unificada G3 con redaction_primitives.py).
HIGH_PRECISION_TOKEN_RES = {
    "aws_access_key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "private_key_block": re.compile(
        r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"
    ),
    "slack_token": re.compile(r"\bxox[abprs]-[0-9A-Za-z-]{10,}\b"),
    "google_api_key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "jwt_token": JWT_RE,
    "db_url_password": DB_URL_PASSWORD_RE,
}
if SHARED_TOKEN_PATTERNS:
    for _pname, _pneedles, _prx in SHARED_TOKEN_PATTERNS:
        if _pname in HIGH_PRECISION_TOKEN_RES:
            HIGH_PRECISION_TOKEN_RES[_pname] = _prx
PRIVATE_IP_RE = re.compile(
    # 100.64.0.0/10 (CGNAT: nodos de la tailnet), N1 C5 tras el incidente del 2026-12-12; un CIDR
    # (100.64.0.0/10) no es una IP de host y no cuenta.
    r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[0-1])(?:\.\d{1,3}){2}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.\d{1,3}){2}(?!/(?:[0-2]?\d|3[01])\b))\b"
    # Agy P1: un /32 es una IP de host (solo /0-/31 cuenta como rango) y la ULA IPv6 de Tailscale.
    r"|\bfd7a:115c:a1e0:[0-9a-f:]*[0-9a-f]"
)
# Hostnames MagicDNS reales de tailnets (<nodo>.tail<hex>.ts.net); excluye placeholders
# documentales como <nodo>.<tailnet>.ts.net o host.example.ts.net.
TAILNET_HOST_RE = re.compile(
    r"\b[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.tail[0-9a-f]{4,}\.ts\.net\b",
    re.IGNORECASE,
)
ESCAPE_SEQUENCE_RE = re.compile(r"\\+[nrt]")
SECRET_WORDS_RE = re.compile(
    r"token|secret|password|api[_-]?key|private[_-]?key",
    re.IGNORECASE,
)
RARE_LINEBREAK_STR_RE = re.compile(r"[\r\v\f\x1c-\x1e\x85\u2028\u2029]")
RARE_LINEBREAK_BYTES = (
    b"\x0b",
    b"\x0c",
    b"\x1c",
    b"\x1d",
    b"\x1e",
    b"\xc2\x85",
    b"\xe2\x80\xa8",
    b"\xe2\x80\xa9",
)

# Extensiones de los registros que ESCRIBEN los hooks. `memory/` es justo donde
# acaba un secreto tecleado en un comando -los hooks registran la invocacion-, y
# hasta el 2026-08-27 el escaner no lo miraba: una credencial ahi dejaba el gate
# verde. Se limita a texto y se excluye `qdrant_storage/`, que son miles de
# ficheros binarios de un indice derivado; recorrerlo costaba 22 s y no contiene
# nada que un humano haya tecleado.
MEMORY_TEXT_SUFFIXES = {".json", ".jsonl", ".md", ".yaml", ".yml", ".txt"}
MEMORY_EXCLUDED_DIRS = {"qdrant_storage"}

# Constantes preservadas para compatibilidad con API publica previa.
SECRET_KEY_WORDS = (
    "token",
    "secret",
    "password",
    "apikey",
    "api_key",
    "api-key",
    "privatekey",
    "private_key",
    "private-key",
)
TOKEN_PREFIX_LITERALS = ("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_", "glpat-", "sk-")
HIGH_PRECISION_LITERALS = {
    "aws_access_key": ("AKIA", "ASIA"),
    "private_key_block": ("-----BEGIN ",),
    "slack_token": ("xox",),
    "google_api_key": ("AIza",),
    "jwt_token": ("eyJ",),
    "db_url_password": ("://",),
}

# Bitmask por categoria para lineas candidatas
M_PREFIX = 1
M_AWS = 2
M_PEM = 4
M_SLACK = 8
M_GOOGLE = 16
M_IP = 32
M_TAILNET = 64
M_ASSIGN = 128
M_JWT = 256
M_DBURL = 512

TOKEN_PREFIX_BYTES = (b"ghp_", b"gho_", b"ghu_", b"ghs_", b"ghr_", b"github_pat_", b"glpat-", b"sk-")
HIGH_PRECISION_SPECS = (
    ("aws_access_key", b"AKIA", M_AWS, HIGH_PRECISION_TOKEN_RES["aws_access_key"]),
    ("aws_access_key", b"ASIA", M_AWS, HIGH_PRECISION_TOKEN_RES["aws_access_key"]),
    ("private_key_block", b"-----BEGIN", M_PEM, HIGH_PRECISION_TOKEN_RES["private_key_block"]),
    ("slack_token", b"xox", M_SLACK, HIGH_PRECISION_TOKEN_RES["slack_token"]),
    ("google_api_key", b"AIza", M_GOOGLE, HIGH_PRECISION_TOKEN_RES["google_api_key"]),
    ("jwt_token", b"eyJ", M_JWT, HIGH_PRECISION_TOKEN_RES["jwt_token"]),
    ("db_url_password", b"://", M_DBURL, HIGH_PRECISION_TOKEN_RES["db_url_password"]),
)
PRIVATE_IP_BYTES = (b"10.", b"192.168.", b"172.", b"100.", b"fd7a:115c:a1e0:")
API_KEY_BYTES = (b"apikey", b"api_key", b"api-key")
PRIVATE_KEY_BYTES = (b"privatekey", b"private_key", b"private-key")

# Cache acotada de claves JSON/asignaciones (evita cientos de miles de regex repetidas)
_SECRET_KEY_CACHE: dict[str, bool] = {}


def _is_secret_key_cached(key: str) -> bool:
    cached = _SECRET_KEY_CACHE.get(key)
    if cached is not None:
        return cached
    res = SECRET_KEY_RE.search(key) is not None
    if len(_SECRET_KEY_CACHE) < 65536:
        _SECRET_KEY_CACHE[key] = res
    return res


def memory_targets(root: Path | None = None) -> list[Path]:
    base_root = ROOT if root is None else root
    memory = base_root / "memory"
    if not memory.exists():
        return []
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(memory):
        dirnames[:] = [d for d in dirnames if d not in MEMORY_EXCLUDED_DIRS]
        dp = Path(dirpath)
        for fname in filenames:
            p = dp / fname
            if p.suffix in MEMORY_TEXT_SUFFIXES and p.is_file():
                out.append(p)
    return out


def _walk_files(base: Path, excluded_name: str | None = None) -> list[Path]:
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(base):
        if excluded_name is not None:
            dirnames[:] = [d for d in dirnames if d != excluded_name]
        dp = Path(dirpath)
        for fname in filenames:
            if excluded_name is not None and fname == excluded_name:
                continue
            p = dp / fname
            if p.is_file():
                out.append(p)
    return out


def default_targets(root: Path | None = None) -> list[Path]:
    base_root = ROOT if root is None else root
    targets: list[Path] = []
    for pattern in ("global/*/settings.json", ".mcp.json", "README.md"):
        targets.extend(path for path in base_root.glob(pattern) if path.is_file())
    for rel_dir in ("scripts", "specs", "examples"):
        base = base_root / rel_dir
        if base.exists():
            targets.extend(_walk_files(base, "__pycache__"))
    rust_src = base_root / "tools" / "layer3-fastscan" / "src"
    if rust_src.exists():
        targets.extend(_walk_files(rust_src, None))
    public_test = base_root / "tests" / "test_autopoiesis_longitudinal_public.py"
    if public_test.is_file():
        targets.append(public_test)
    docs = base_root / "docs"
    if docs.exists():
        targets.extend(
            p for p in _walk_files(docs, "archive")
            if "__pycache__" not in p.parts
        )
    targets.extend(memory_targets(base_root))
    return sorted(set(targets))


def display_path(path: Path, root: Path | None = None) -> str:
    base_root = ROOT if root is None else root
    try:
        return str(path.relative_to(base_root))
    except ValueError:
        return str(path)


def looks_literal(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    clean = value.strip()
    if len(clean) < 12:
        return False
    if PLACEHOLDER_RE.search(clean):
        return False
    # `os.environ/NOMBRE` es la forma de LiteLLM para referenciar una variable, y
    # pertenece a la misma clase que `env:` y `secret:`: nombra el secreto, no lo
    # contiene. Faltaba, y el escaner marcaba seis lineas correctas del handoff del
    # sidecar --`api_key: os.environ/ZAI_API_KEY`-- como literales. El coste no era
    # el ruido: ese documento quedaba fuera de `penta_context_v2` para siempre, y al
    # contar como deuda vencida impedia que `handoff_rag_coverage.py` pudiera pasar
    # nunca. Medido el 2026-09-05.
    if clean.startswith(("env:", "file:", "secret:", "os.environ/", "/")):
        return False
    if "@" in clean and "." in clean:
        return False
    return True


def _scan_json_dict(d: dict[str, Any], prefix: str, disp: str, findings: list[str]) -> None:
    key_check = _is_secret_key_cached
    for key, child in d.items():
        key_text = key if type(key) is str else str(key)
        t = type(child)
        if t is str:
            if len(child) >= 12 and key_check(key_text) and looks_literal(child):
                findings.append(f"{disp}:{prefix}{key_text}: secret literal")
        elif t is dict:
            if child:
                _scan_json_dict(child, f"{prefix}{key_text}.", disp, findings)
        elif t is list:
            if child:
                _scan_json_list(child, f"{prefix}{key_text}.", disp, findings)


def _scan_json_list(items: list[Any], prefix: str, disp: str, findings: list[str]) -> None:
    for idx, child in enumerate(items):
        t = type(child)
        if t is dict:
            if child:
                _scan_json_dict(child, f"{prefix}{idx}.", disp, findings)
        elif t is list:
            if child:
                _scan_json_list(child, f"{prefix}{idx}.", disp, findings)


def scan_json_value(
    path: Path,
    value: Any,
    trail: tuple[str, ...],
    findings: list[str],
    *,
    root: Path | None = None,
) -> None:
    disp = display_path(path, root)
    prefix = f"{'.'.join(trail)}." if trail else ""
    if isinstance(value, dict):
        _scan_json_dict(value, prefix, disp, findings)
    elif isinstance(value, list):
        _scan_json_list(value, prefix, disp, findings)


def _eval_masked_line(
    disp: str,
    idx: int,
    line: str,
    mask: int,
    out: list[str],
) -> None:
    if (mask & M_PREFIX) and TOKEN_PREFIX_RE.search(line):
        out.append(f"{disp}:{idx}: token literal")
    if (mask & M_AWS) and HIGH_PRECISION_TOKEN_RES["aws_access_key"].search(line):
        out.append(f"{disp}:{idx}: aws_access_key literal")
    if (mask & M_PEM) and HIGH_PRECISION_TOKEN_RES["private_key_block"].search(line):
        out.append(f"{disp}:{idx}: private_key_block literal")
    if (mask & M_SLACK) and HIGH_PRECISION_TOKEN_RES["slack_token"].search(line):
        out.append(f"{disp}:{idx}: slack_token literal")
    if (mask & M_GOOGLE) and HIGH_PRECISION_TOKEN_RES["google_api_key"].search(line):
        out.append(f"{disp}:{idx}: google_api_key literal")
    if (mask & M_JWT) and HIGH_PRECISION_TOKEN_RES["jwt_token"].search(line):
        out.append(f"{disp}:{idx}: jwt_token literal")
    if mask & M_DBURL:
        for dbm in HIGH_PRECISION_TOKEN_RES["db_url_password"].finditer(line):
            pwd = dbm.group(2)
            # Full-match placeholder check only (never bypass real passwords containing `$`, e.g. Sup$rSecr3t99).
            if not DB_URL_PLACEHOLDER_RE.fullmatch(pwd):
                out.append(f"{disp}:{idx}: db_url_password literal")
                break
    if (mask & M_IP) and PRIVATE_IP_RE.search(line):
        out.append(f"{disp}:{idx}: private ip literal")
    if (mask & M_TAILNET) and TAILNET_HOST_RE.search(line):
        out.append(f"{disp}:{idx}: tailnet hostname literal")
    if mask & M_ASSIGN:
        for match in ASSIGNMENT_RE.finditer(line):
            key = match.group("key")
            if _is_secret_key_cached(key) and looks_literal(match.group("value")):
                out.append(f"{disp}:{idx}:{key}: secret literal")


def _collect_bytes_spans(
    buf: bytes,
    needle: bytes,
    bit: int,
    spans: dict[int, list[int]],
) -> None:
    """Jump directly to matching lines via C two-way `bytes.find`, accumulating category bitmask."""
    n = len(buf)
    pos = 0
    find = buf.find
    rfind = buf.rfind
    while pos < n:
        hit = find(needle, pos)
        if hit == -1:
            break
        ls = rfind(b"\n", 0, hit) + 1
        le = find(b"\n", hit)
        if le == -1:
            le = n
        entry = spans.get(ls)
        if entry is None:
            spans[ls] = [le, bit]
        else:
            entry[1] |= bit
        pos = le + 1


def _active_secret_words_in_low(low_b: bytes) -> list[bytes]:
    found: list[bytes] = []
    if b"token" in low_b:
        found.append(b"token")
    if b"secret" in low_b:
        found.append(b"secret")
    if b"password" in low_b:
        found.append(b"password")
    if b"key" in low_b:
        if b"api" in low_b:
            for w in API_KEY_BYTES:
                if w in low_b:
                    found.append(w)
        if b"private" in low_b:
            for w in PRIVATE_KEY_BYTES:
                if w in low_b:
                    found.append(w)
    return found


def scan_lines(
    path: Path,
    text: str,
    findings: list[str],
    *,
    include_private_ips: bool,
    root: Path | None = None,
) -> None:
    disp = display_path(path, root)
    is_py = path.suffix == ".py"
    base_mask = 0
    if any(lit in text for lit in TOKEN_PREFIX_LITERALS):
        base_mask |= M_PREFIX
    if "AKIA" in text or "ASIA" in text:
        base_mask |= M_AWS
    if "-----BEGIN" in text:
        base_mask |= M_PEM
    if "xox" in text:
        base_mask |= M_SLACK
    if "AIza" in text:
        base_mask |= M_GOOGLE
    if "eyJ" in text:
        base_mask |= M_JWT
    if "://" in text:
        base_mask |= M_DBURL
    if include_private_ips:
        if any(lit in text for lit in ("10.", "192.168.", "172.", "100.", "fd7a:115c:a1e0:")):
            base_mask |= M_IP
        if ".ts.net" in text.lower():
            base_mask |= M_TAILNET
    if (not is_py) and (":" in text or "=" in text) and SECRET_WORDS_RE.search(text):
        base_mask |= M_ASSIGN
    if not base_mask:
        return
    for idx, line in enumerate(text.splitlines(), start=1):
        m = base_mask
        if (m & M_ASSIGN) and not SECRET_WORDS_RE.search(line):
            m &= ~M_ASSIGN
        _eval_masked_line(disp, idx, line, m, findings)


def scan_unescaped(
    path: Path,
    text: str,
    findings: list[str],
    *,
    include_private_ips: bool,
    root: Path | None = None,
) -> None:
    """Repite el escaneo sobre el texto con los escapes convertidos en espacios.

    POR QUE (medido el 2026-08-27). Los hooks de memoria registran el comando
    ejecutado, y un secreto tecleado alli llega como
    `printf "username=cl\\npassword=SECRETO\\n"`. Sobre el texto crudo, ASSIGNMENT_RE
    captura la clave `npassword` -con la `n` del escape pegada delante-, y
    SECRET_KEY_RE, anclado en `(^|[_-])`, no la reconoce como `password`.
    """
    normalizado = ESCAPE_SEQUENCE_RE.sub(" ", text)
    if normalizado != text:
        scan_lines(path, normalizado, findings, include_private_ips=include_private_ips, root=root)


def _scan_lines_rare_fallback(
    disp: str,
    text: str,
    is_py: bool,
    include_private_ips: bool,
    findings: list[str],
) -> None:
    base_mask = 0
    if any(lit in text for lit in TOKEN_PREFIX_LITERALS):
        base_mask |= M_PREFIX
    if "AKIA" in text or "ASIA" in text:
        base_mask |= M_AWS
    if "-----BEGIN" in text:
        base_mask |= M_PEM
    if "xox" in text:
        base_mask |= M_SLACK
    if "AIza" in text:
        base_mask |= M_GOOGLE
    if "eyJ" in text:
        base_mask |= M_JWT
    if "://" in text:
        base_mask |= M_DBURL
    if include_private_ips:
        if any(lit in text for lit in ("10.", "192.168.", "172.", "100.", "fd7a:115c:a1e0:")):
            base_mask |= M_IP
        if ".ts.net" in text.lower():
            base_mask |= M_TAILNET
    if (not is_py) and (":" in text or "=" in text) and SECRET_WORDS_RE.search(text):
        base_mask |= M_ASSIGN
    if not base_mask:
        return
    has_backslash = "\\" in text
    unescaped_findings: list[str] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        m = base_mask
        if (m & M_ASSIGN) and not SECRET_WORDS_RE.search(line):
            m &= ~M_ASSIGN
        _eval_masked_line(disp, idx, line, m, findings)
        if has_backslash and "\\" in line:
            norm = ESCAPE_SEQUENCE_RE.sub(" ", line)
            if norm != line:
                _eval_masked_line(disp, idx, norm, m, unescaped_findings)
    findings.extend(unescaped_findings)


KNOWN_BINARY_SUFFIXES: frozenset[str] = frozenset({
    ".png", ".webp", ".jpg", ".jpeg", ".gif", ".ico", ".pdf",
    ".pyc", ".pyo", ".gz", ".wasm", ".so", ".o",
})
_NON_ASCII_CTRL_BYTES_RE = re.compile(rb"[\x00-\x08\x0b-\x1f\x7f-\xff]+")


def _detect_bomless_utf16(raw: bytes) -> str | None:
    """Detect BOM-less UTF-16-LE or UTF-16-BE text via zero-byte stride heuristic (P9)."""
    sample = raw[:4096]
    if len(sample) < 4 or (len(sample) % 2) != 0:
        return None
    half = len(sample) // 2
    odd_zeros = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
    even_zeros = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
    if odd_zeros / half >= 0.30 and even_zeros / half <= 0.10:
        return "utf-16-le"
    if even_zeros / half >= 0.30 and odd_zeros / half <= 0.10:
        return "utf-16-be"
    return None


def _scan_sqlite_file(
    path: Path,
    *,
    include_private_ips: bool,
    root: Path | None,
) -> tuple[list[str], list[str]]:
    """Read-only SQLite text cell scanner so .autopoiesis/memory/shadow.sqlite3 is truly covered (P9)."""
    disp = display_path(path, root)
    findings: list[str] = []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            tables = [
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                if isinstance(r[0], str)
            ]
            for tbl in tables:
                safe_tbl = tbl.replace('"', '""')
                for row in conn.execute(f'SELECT * FROM "{safe_tbl}"').fetchall():
                    parts = [str(v) for v in row if isinstance(v, str) and v]
                    if parts:
                        blob = "\n".join(parts)
                        findings.extend(
                            scan_text(path, blob, include_private_ips=include_private_ips, root=root)
                        )
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return [], [f"{disp}:unscanned_sqlite:{type(exc).__name__}"]
    return list(dict.fromkeys(findings)), []


def _detect_bomless_utf32(raw: bytes) -> str | None:
    """Detect BOM-less UTF-32-LE/BE ASCII-heavy text (S1)."""
    if len(raw) < 16 or (len(raw) % 4) != 0:
        return None
    sample = raw[: min(len(raw), 4096)]
    sample = sample[: (len(sample) // 4) * 4]
    n_quads = len(sample) // 4
    if n_quads == 0:
        return None
    le_hits = sum(
        1 for i in range(0, len(sample), 4)
        if sample[i] != 0 and sample[i + 1] == 0 and sample[i + 2] == 0 and sample[i + 3] == 0
    )
    be_hits = sum(
        1 for i in range(0, len(sample), 4)
        if sample[i] == 0 and sample[i + 1] == 0 and sample[i + 2] == 0 and sample[i + 3] != 0
    )
    if le_hits / n_quads >= 0.60:
        return "utf-32-le"
    if be_hits / n_quads >= 0.60:
        return "utf-32-be"
    return None


def _scan_bytes_with_status(
    path: Path,
    raw: bytes,
    *,
    include_private_ips: bool = False,
    root: Path | None = None,
    utf8_verified: bool = False,
) -> tuple[list[str], list[str]]:
    if not utf8_verified:
        # S1: Check UTF-32 BOM BEFORE UTF-16 BOM (since UTF-32-LE BOM \xff\xfe\x00\x00 starts with \xff\xfe).
        if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
            try:
                decoded = raw.decode("utf-32")
            except UnicodeDecodeError:
                return [], [f"{display_path(path, root)}:unscanned_decode_error:utf32"]
            return scan_text(path, decoded, include_private_ips=include_private_ips, root=root), []

        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            try:
                decoded = raw.decode("utf-16")
            except UnicodeDecodeError:
                return [], [f"{display_path(path, root)}:unscanned_decode_error:utf16"]
            return scan_text(path, decoded, include_private_ips=include_private_ips, root=root), []

        # P9: Check SQLite magic header & BOM-less UTF-32/UTF-16 BEFORE trusting UTF-8 (since NUL is valid UTF-8).
        if raw.startswith(b"SQLite format 3\x00"):
            sql_hits, sql_unsc = _scan_sqlite_file(path, include_private_ips=include_private_ips, root=root)
            if sql_hits or sql_unsc:
                return sql_hits, sql_unsc
            ascii_runs = _NON_ASCII_CTRL_BYTES_RE.sub(b"\n", raw).decode("ascii", errors="ignore")
            raw_hits = scan_text(path, ascii_runs, include_private_ips=include_private_ips, root=root)
            return raw_hits, []

        if b"\x00" in raw:
            u32_enc = _detect_bomless_utf32(raw)
            if u32_enc is not None:
                try:
                    decoded_u32 = raw.decode(u32_enc)
                    return scan_text(path, decoded_u32, include_private_ips=include_private_ips, root=root), []
                except UnicodeDecodeError:
                    pass
            u16_enc = _detect_bomless_utf16(raw)
            if u16_enc is not None:
                try:
                    decoded_u16 = raw.decode(u16_enc)
                    return scan_text(path, decoded_u16, include_private_ips=include_private_ips, root=root), []
                except UnicodeDecodeError:
                    pass
            # Non-UTF-16 binary blob with NUL bytes: always scan ASCII/latin-1 runs first, then fail-closed if unknown binary.
            decoded_latin1 = raw.replace(b"\x00", b"\n").decode("latin-1")
            hits = scan_text(path, decoded_latin1, include_private_ips=include_private_ips, root=root)
            if not hits:
                ascii_runs = _NON_ASCII_CTRL_BYTES_RE.sub(b"\n", raw).decode("ascii", errors="ignore")
                hits = scan_text(path, ascii_runs, include_private_ips=include_private_ips, root=root)
            if hits:
                return hits, []
            if path.suffix.lower() not in KNOWN_BINARY_SUFFIXES:
                return [], [f"{display_path(path, root)}:unscanned_binary_nul"]
            return [], []

        try:
            raw.decode("utf-8")
            utf8_verified = True
        except UnicodeDecodeError:
            decoded_latin1 = raw.decode("latin-1")
            return scan_text(path, decoded_latin1, include_private_ips=include_private_ips, root=root), []
    return (
        _scan_utf8_bytes(
            path,
            raw,
            include_private_ips=include_private_ips,
            root=root,
            utf8_verified=utf8_verified,
        ),
        [],
    )


def _scan_bytes(
    path: Path,
    raw: bytes,
    *,
    include_private_ips: bool = False,
    root: Path | None = None,
    utf8_verified: bool = False,
) -> list[str]:
    return _scan_bytes_with_status(
        path,
        raw,
        include_private_ips=include_private_ips,
        root=root,
        utf8_verified=utf8_verified,
    )[0]


def _scan_utf8_bytes(
    path: Path,
    raw: bytes,
    *,
    include_private_ips: bool = False,
    root: Path | None = None,
    utf8_verified: bool = False,
) -> list[str]:
    if not raw:
        return []

    disp = display_path(path, root)
    suffix = path.suffix
    is_py = suffix == ".py"
    is_json = suffix == ".json"
    findings: list[str] = []

    if b"\r" in raw:
        raw = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")

    active_prefix_needles = [lit for lit in TOKEN_PREFIX_BYTES if lit in raw]
    active_precise_specs = [
        (lit, bit) for _, lit, bit, _ in HIGH_PRECISION_SPECS if lit in raw
    ]
    active_ip_needles = (
        [lit for lit in PRIVATE_IP_BYTES if lit in raw] if include_private_ips else []
    )

    has_sep = (b":" in raw) or (b"=" in raw)
    need_low = is_json or include_private_ips or (not is_py and has_sep)
    low_b = raw.lower() if need_low else b""

    active_secret_words = (
        _active_secret_words_in_low(low_b)
        if (is_json or (not is_py and has_sep))
        else []
    )
    has_tailnet = include_private_ips and (b".ts.net" in low_b)
    has_assign = (not is_py) and has_sep and bool(active_secret_words)

    if is_json and (active_secret_words or b"\\u" in raw):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return []
        utf8_verified = True
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if parsed is not None:
            if type(parsed) is dict:
                _scan_json_dict(parsed, "", disp, findings)
            elif type(parsed) is list:
                _scan_json_list(parsed, "", disp, findings)

    if not (
        active_prefix_needles
        or active_precise_specs
        or active_ip_needles
        or has_tailnet
        or has_assign
    ):
        if findings and not utf8_verified:
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError:
                return []
        return list(dict.fromkeys(findings))

    # Fast C `in` check for rare non-LF linebreaks
    if any(lb in raw for lb in RARE_LINEBREAK_BYTES):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return []
        _scan_lines_rare_fallback(disp, text, is_py, include_private_ips, findings)
        return list(dict.fromkeys(findings))

    spans: dict[int, list[int]] = {}
    for needle in active_prefix_needles:
        _collect_bytes_spans(raw, needle, M_PREFIX, spans)
    for lit, bit in active_precise_specs:
        _collect_bytes_spans(raw, lit, bit, spans)
    for needle in active_ip_needles:
        _collect_bytes_spans(raw, needle, M_IP, spans)
    if has_tailnet:
        _collect_bytes_spans(low_b, b".ts.net", M_TAILNET, spans)
    if has_assign:
        for w in active_secret_words:
            _collect_bytes_spans(low_b, w, M_ASSIGN, spans)

    if not spans:
        return list(dict.fromkeys(findings))

    has_backslash = b"\\" in raw
    unescaped_findings: list[str] = []

    prev_ls = 0
    line_no = 1
    for ls in sorted(spans):
        le, mask = spans[ls]
        if ls > prev_ls:
            line_no += raw.count(b"\n", prev_ls, ls)
            prev_ls = ls
        line_bytes = raw[ls:le]
        try:
            line = line_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return []
        _eval_masked_line(disp, line_no, line, mask, findings)
        if has_backslash and "\\" in line:
            norm = ESCAPE_SEQUENCE_RE.sub(" ", line)
            if norm != line:
                _eval_masked_line(disp, line_no, norm, mask, unescaped_findings)

    findings.extend(unescaped_findings)
    if findings and not utf8_verified:
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            return []
    return list(dict.fromkeys(findings))


def scan_text(
    path: Path,
    text: str,
    *,
    include_private_ips: bool = False,
    root: Path | None = None,
) -> list[str]:
    if "\r" in text or RARE_LINEBREAK_STR_RE.search(text):
        disp = display_path(path, root)
        findings: list[str] = []
        if path.suffix == ".json":
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            if parsed is not None:
                if type(parsed) is dict:
                    _scan_json_dict(parsed, "", disp, findings)
                elif type(parsed) is list:
                    _scan_json_list(parsed, "", disp, findings)
        _scan_lines_rare_fallback(disp, text, path.suffix == ".py", include_private_ips, findings)
        return list(dict.fromkeys(findings))
    return _scan_bytes(
        path,
        text.encode("utf-8"),
        include_private_ips=include_private_ips,
        root=root,
        utf8_verified=True,
    )


def scan_path(
    path: Path,
    *,
    include_private_ips: bool = False,
    root: Path | None = None,
) -> list[str]:
    return scan_path_with_status(path, include_private_ips=include_private_ips, root=root)[0]


def scan_path_with_status(
    path: Path,
    *,
    include_private_ips: bool = False,
    root: Path | None = None,
) -> tuple[list[str], list[str]]:
    """Return (findings, unscanned_reasons). Fail-closed on missing, broken symlink, binary NUL, or unreadable paths."""
    disp = display_path(path, root)
    if path.is_symlink() and not path.exists():
        return [], [f"{disp}:broken_symlink"]
    if not path.exists():
        return [], [f"{disp}:missing_path"]
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return [], [f"{disp}:unreadable:{type(exc).__name__}"]
    return _scan_bytes_with_status(path, raw, include_private_ips=include_private_ips, root=root)


DEFAULT_EXCLUDED_DIR_NAMES: frozenset[str] = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    "target",
    "dist",
    "build",
    ".tox",
})
WARN_ON_SKIP_DIRS: frozenset[str] = frozenset({"target", "dist", "build"})


def _is_default_excluded_dir(dir_path: Path) -> bool:
    return dir_path.name in DEFAULT_EXCLUDED_DIR_NAMES


def iter_scan_paths_with_status(
    paths: Iterable[Path],
    *,
    use_default_excludes: bool = True,
) -> tuple[list[Path], list[str], dict[str, int]]:
    targets: list[Path] = []
    unscanned: list[str] = []
    skipped_warn: dict[str, int] = {}
    for path in paths:
        if path.is_symlink() and not path.exists():
            unscanned.append(f"{path}:broken_symlink")
            continue
        if not path.exists():
            unscanned.append(f"{path}:missing_path")
            continue
        if path.is_dir():
            def _on_walk_error(err: OSError) -> None:
                unscanned.append(f"{err.filename or path}:unreadable_dir:{type(err).__name__}")

            for cur_root, dirnames, filenames in os.walk(path, onerror=_on_walk_error, followlinks=False):
                cur_p = Path(cur_root)
                kept: list[str] = []
                for d in sorted(dirnames):
                    dp = cur_p / d
                    if dp.is_symlink():
                        unscanned.append(f"{dp}:symlinked_dir_unscanned")
                        continue
                    if use_default_excludes and _is_default_excluded_dir(dp):
                        if d in WARN_ON_SKIP_DIRS:
                            skipped_warn[d] = skipped_warn.get(d, 0) + 1
                        continue
                    kept.append(d)
                dirnames[:] = kept
                for fname in sorted(filenames):
                    fpath = cur_p / fname
                    if fpath.is_symlink() and not fpath.exists():
                        unscanned.append(f"{fpath}:broken_symlink")
                        continue
                    if fpath.is_file():
                        targets.append(fpath.resolve())
        elif path.is_file():
            targets.append(path.resolve())
        else:
            unscanned.append(f"{path}:unsupported_entry")
    return targets, unscanned, skipped_warn


def iter_scan_paths(paths: Iterable[Path], *, use_default_excludes: bool = True) -> list[Path]:
    targets, _, _ = iter_scan_paths_with_status(paths, use_default_excludes=use_default_excludes)
    return targets


def _resolve_workers(workers: int) -> int:
    if workers == 0:
        return os.cpu_count() or 1
    return max(1, workers)


def _scan_chunk_worker(args: tuple[list[tuple[int, str]], bool, str]) -> list[tuple[int, list[str], list[str]]]:
    chunk, include_private_ips, root_str = args
    root = Path(root_str)
    out: list[tuple[int, list[str], list[str]]] = []
    for idx, p_str in chunk:
        res, unsc = scan_path_with_status(Path(p_str), include_private_ips=include_private_ips, root=root)
        if res or unsc:
            out.append((idx, res, unsc))
    return out


def _can_use_process_pool() -> bool:
    mod = sys.modules.get(__name__)
    return mod is not None and getattr(mod, "_scan_chunk_worker", None) is _scan_chunk_worker


def scan_paths_with_status(
    paths: Iterable[Path],
    *,
    include_private_ips: bool = False,
    root: Path | None = None,
    workers: int = 1,
    use_default_excludes: bool = True,
) -> tuple[list[str], list[str], dict[str, int]]:
    files, unscanned, skipped_warn = iter_scan_paths_with_status(
        paths, use_default_excludes=use_default_excludes
    )
    n_proc = _resolve_workers(workers)
    if n_proc <= 1 or len(files) < 16 or not _can_use_process_pool():
        findings: list[str] = []
        for path in files:
            f_hits, u_hits = scan_path_with_status(path, include_private_ips=include_private_ips, root=root)
            findings.extend(f_hits)
            unscanned.extend(u_hits)
        return findings, unscanned, skipped_warn

    base_root = ROOT if root is None else root
    n_workers = min(n_proc, len(files))
    sized: list[tuple[int, int, str]] = []
    for idx, p in enumerate(files):
        try:
            sz = p.stat().st_size
        except OSError:
            sz = 0
        sized.append((sz, idx, str(p)))
    sized.sort(reverse=True)

    buckets: list[list[tuple[int, str]]] = [[] for _ in range(n_workers)]
    loads = [0] * n_workers
    for sz, idx, p_str in sized:
        best = min(range(n_workers), key=loads.__getitem__)
        buckets[best].append((idx, p_str))
        loads[best] += sz

    tasks = [(b, include_private_ips, str(base_root)) for b in buckets if b]
    per_index: dict[int, tuple[list[str], list[str]]] = {}
    try:
        with ProcessPoolExecutor(max_workers=len(tasks)) as pool:
            for res_list in pool.map(_scan_chunk_worker, tasks):
                for idx, found, unsc in res_list:
                    per_index[idx] = (found, unsc)
    except (OSError, PermissionError):
        findings = []
        for path in files:
            f_hits, u_hits = scan_path_with_status(path, include_private_ips=include_private_ips, root=root)
            findings.extend(f_hits)
            unscanned.extend(u_hits)
        return findings, unscanned, skipped_warn

    findings = []
    for idx in sorted(per_index):
        findings.extend(per_index[idx][0])
        unscanned.extend(per_index[idx][1])
    return findings, unscanned, skipped_warn


def scan_paths(
    paths: Iterable[Path],
    *,
    include_private_ips: bool = False,
    root: Path | None = None,
    workers: int = 1,
    use_default_excludes: bool = True,
) -> list[str]:
    findings, _, _ = scan_paths_with_status(
        paths,
        include_private_ips=include_private_ips,
        root=root,
        workers=workers,
        use_default_excludes=use_default_excludes,
    )
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Detect secret literals in penta-agent tracked config/code/docs."
    )
    parser.add_argument("paths", nargs="*", help="Optional paths to scan instead of default repo targets.")
    parser.add_argument("--include-private-ips", action="store_true", help="also flag RFC1918 private IP literals")
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Repository root for default_targets() and display_path().",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=0,
        help="Number of worker processes (0=auto CPU count for >=16 files, 1=single-process).",
    )
    parser.add_argument(
        "--no-default-excludes",
        action="store_true",
        help="Disable default exclusions (.git, node_modules, .venv, target, dist, build).",
    )
    args = parser.parse_args()

    root = args.root.resolve() if args.root is not None else ROOT
    workers = _resolve_workers(args.workers)
    paths = [Path(item).resolve() for item in args.paths] if args.paths else default_targets(root)
    findings, unscanned, skipped_warn = scan_paths_with_status(
        paths,
        include_private_ips=args.include_private_ips,
        root=root,
        workers=workers,
        use_default_excludes=not args.no_default_excludes,
    )

    if skipped_warn:
        summary = ", ".join(f"{k}={v}" for k, v in sorted(skipped_warn.items()))
        print(
            f"NOTE: skipped default-excluded dir(s): {summary} (pass --no-default-excludes to scan them)",
            file=sys.stderr,
        )
    if findings:
        for finding in findings:
            print(f"FAIL {finding}")
        for u in unscanned:
            print(f"UNSCANNED {u}", file=sys.stderr)
        return 1
    if unscanned:
        for u in unscanned:
            print(f"UNSCANNED {u}", file=sys.stderr)
        return 2
    print("OK: no secret literals detected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
