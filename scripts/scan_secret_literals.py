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
import sys
from typing import Any, Iterable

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
    r"(\$|<|>|\{|\}|REDACT|PLACEHOLDER|EXAMPLE|CHANGEME|__|xxx)",
    re.IGNORECASE,
)
TOKEN_PREFIX_RE = re.compile(r"\b(?:ghp_|glpat-|sk-)[A-Za-z0-9_\-\.\+/=]{16,}")
# Formas de prefijo fijo y longitud conocida (2026-09-06, F3 del contrato rag-shadow-model).
# Medido antes: ninguna de las dos capas las reconocia. Son de alta precision: no hay prosa
# que produzca `AKIA` + 16 mayusculas/digitos ni `AIza` + 35 caracteres de token.
HIGH_PRECISION_TOKEN_RES = {
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private_key_block": re.compile(
        r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY(?: BLOCK)?-----"
    ),
    "slack_token": re.compile(r"\bxox[abprs]-[0-9A-Za-z-]{10,}"),
    "google_api_key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
}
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
TOKEN_PREFIX_LITERALS = ("ghp_", "glpat-", "sk-")
HIGH_PRECISION_LITERALS = {
    "aws_access_key": "AKIA",
    "private_key_block": "-----BEGIN ",
    "slack_token": "xox",
    "google_api_key": "AIza",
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

TOKEN_PREFIX_BYTES = (b"ghp_", b"glpat-", b"sk-")
HIGH_PRECISION_SPECS = (
    ("aws_access_key", b"AKIA", M_AWS, HIGH_PRECISION_TOKEN_RES["aws_access_key"]),
    ("private_key_block", b"-----BEGIN", M_PEM, HIGH_PRECISION_TOKEN_RES["private_key_block"]),
    ("slack_token", b"xox", M_SLACK, HIGH_PRECISION_TOKEN_RES["slack_token"]),
    ("google_api_key", b"AIza", M_GOOGLE, HIGH_PRECISION_TOKEN_RES["google_api_key"]),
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
        targets.extend(_walk_files(docs, "archive"))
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
    if (mask & M_IP) and PRIVATE_IP_RE.search(line):
        out.append(f"{disp}:{idx}: private ip literal")
    if (mask & M_TAILNET) and TAILNET_HOST_RE.search(line):
        out.append(f"{disp}:{idx}: tailnet hostname literal")
    if mask & M_ASSIGN:
        match = ASSIGNMENT_RE.search(line)
        if match:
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
    if "AKIA" in text:
        base_mask |= M_AWS
    if "-----BEGIN" in text:
        base_mask |= M_PEM
    if "xox" in text:
        base_mask |= M_SLACK
    if "AIza" in text:
        base_mask |= M_GOOGLE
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
    if "AKIA" in text:
        base_mask |= M_AWS
    if "-----BEGIN" in text:
        base_mask |= M_PEM
    if "xox" in text:
        base_mask |= M_SLACK
    if "AIza" in text:
        base_mask |= M_GOOGLE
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


def _scan_bytes(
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
    try:
        raw = path.read_bytes()
    except OSError:
        # Un fichero ilegible (permisos, borrado en carrera, dispositivo) no puede
        # abortar la corrida entera: antes un PermissionError dentro de
        # memory/qdrant_storage/ mataba el escaner y ninguna ruta posterior se miraba.
        return []
    return _scan_bytes(path, raw, include_private_ips=include_private_ips, root=root)


def iter_scan_paths(paths: Iterable[Path]) -> list[Path]:
    targets: list[Path] = []
    for path in paths:
        if path.is_dir():
            targets.extend(child.resolve() for child in path.rglob("*") if child.is_file())
        elif path.is_file():
            targets.append(path.resolve())
    return targets


def _resolve_workers(workers: int) -> int:
    if workers == 0:
        return os.cpu_count() or 1
    return max(1, workers)


def _scan_chunk_worker(args: tuple[list[tuple[int, str]], bool, str]) -> list[tuple[int, list[str]]]:
    chunk, include_private_ips, root_str = args
    root = Path(root_str)
    out: list[tuple[int, list[str]]] = []
    for idx, p_str in chunk:
        res = scan_path(Path(p_str), include_private_ips=include_private_ips, root=root)
        if res:
            out.append((idx, res))
    return out


def _can_use_process_pool() -> bool:
    mod = sys.modules.get(__name__)
    return mod is not None and getattr(mod, "_scan_chunk_worker", None) is _scan_chunk_worker


def scan_paths(
    paths: Iterable[Path],
    *,
    include_private_ips: bool = False,
    root: Path | None = None,
    workers: int = 1,
) -> list[str]:
    files = iter_scan_paths(paths)
    n_proc = _resolve_workers(workers)
    if n_proc <= 1 or len(files) < 16 or not _can_use_process_pool():
        findings: list[str] = []
        for path in files:
            findings.extend(scan_path(path, include_private_ips=include_private_ips, root=root))
        return findings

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
    per_index: dict[int, list[str]] = {}
    try:
        with ProcessPoolExecutor(max_workers=len(tasks)) as pool:
            for res_list in pool.map(_scan_chunk_worker, tasks):
                for idx, found in res_list:
                    per_index[idx] = found
    except (OSError, PermissionError):
        findings = []
        for path in files:
            findings.extend(scan_path(path, include_private_ips=include_private_ips, root=root))
        return findings

    findings = []
    for idx in sorted(per_index):
        findings.extend(per_index[idx])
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
    args = parser.parse_args()

    root = args.root.resolve() if args.root is not None else ROOT
    workers = _resolve_workers(args.workers)
    paths = [Path(item).resolve() for item in args.paths] if args.paths else default_targets(root)
    findings = scan_paths(paths, include_private_ips=args.include_private_ips, root=root, workers=workers)

    if findings:
        for finding in findings:
            print(f"FAIL {finding}")
        return 1
    print("OK: no secret literals detected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
