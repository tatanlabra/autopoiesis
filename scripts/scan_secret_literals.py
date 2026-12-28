#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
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
PLACEHOLDER_RE = re.compile(r"(\$|<|>|\{|\}|REDACT|PLACEHOLDER|EXAMPLE|CHANGEME|__|xxx)", re.IGNORECASE)
TOKEN_PREFIX_RE = re.compile(r"\b(?:ghp_|glpat-|sk-)[A-Za-z0-9_\-\.\+/=]{16,}")
# Formas de prefijo fijo y longitud conocida (2026-09-06, F3 del contrato rag-shadow-model).
# Medido antes: ninguna de las dos capas las reconocia. Son de alta precision: no hay prosa
# que produzca `AKIA` + 16 mayusculas/digitos ni `AIza` + 35 caracteres de token.
HIGH_PRECISION_TOKEN_RES = {
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private_key_block": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY(?: BLOCK)?-----"),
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


def default_targets() -> list[Path]:
    targets: list[Path] = []
    for pattern in ("global/*/settings.json", ".mcp.json", "README.md"):
        targets.extend(path for path in ROOT.glob(pattern) if path.is_file())
    for rel_dir in ("scripts", "specs", "examples"):
        base = ROOT / rel_dir
        if base.exists():
            targets.extend(
                path
                for path in base.rglob("*")
                if path.is_file() and "__pycache__" not in path.relative_to(base).parts
            )
    rust_src = ROOT / "tools" / "layer3-fastscan" / "src"
    if rust_src.exists():
        targets.extend(path for path in rust_src.rglob("*") if path.is_file())
    public_test = ROOT / "tests" / "test_autopoiesis_longitudinal_public.py"
    if public_test.is_file():
        targets.append(public_test)
    docs = ROOT / "docs"
    if docs.exists():
        targets.extend(
            path
            for path in docs.rglob("*")
            if path.is_file() and "archive" not in path.relative_to(docs).parts
        )
    targets.extend(memory_targets())
    return sorted(set(targets))


# Extensiones de los registros que ESCRIBEN los hooks. `memory/` es justo donde
# acaba un secreto tecleado en un comando -los hooks registran la invocacion-, y
# hasta el 2026-08-27 el escaner no lo miraba: una credencial ahi dejaba el gate
# verde. Se limita a texto y se excluye `qdrant_storage/`, que son miles de
# ficheros binarios de un indice derivado; recorrerlo costaba 22 s y no contiene
# nada que un humano haya tecleado.
MEMORY_TEXT_SUFFIXES = {".json", ".jsonl", ".md", ".yaml", ".yml", ".txt"}
MEMORY_EXCLUDED_DIRS = {"qdrant_storage"}


def memory_targets() -> list[Path]:
    memory = ROOT / "memory"
    if not memory.exists():
        return []
    return [
        path
        for path in memory.rglob("*")
        if path.is_file()
        and path.suffix in MEMORY_TEXT_SUFFIXES
        and not (MEMORY_EXCLUDED_DIRS & set(path.relative_to(memory).parts[:-1]))
    ]


def display_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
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


def scan_json_value(path: Path, value: Any, trail: tuple[str, ...], findings: list[str]) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            key_text = str(key)
            if SECRET_KEY_RE.search(key_text) and looks_literal(child):
                findings.append(f"{display_path(path)}:{'.'.join((*trail, key_text))}: secret literal")
            scan_json_value(path, child, (*trail, key_text), findings)
        return
    if isinstance(value, list):
        for idx, child in enumerate(value):
            scan_json_value(path, child, (*trail, str(idx)), findings)


ESCAPE_SEQUENCE_RE = re.compile(r"\\+[nrt]")


def scan_unescaped(path: Path, text: str, findings: list[str], *, include_private_ips: bool) -> None:
    """Repite el escaneo sobre el texto con los escapes convertidos en espacios.

    POR QUE (medido el 2026-08-27). Los hooks de memoria registran el comando
    ejecutado, y un secreto tecleado alli llega como
    `printf "username=cl\\npassword=SECRETO\\n"`. Sobre el texto crudo, ASSIGNMENT_RE
    captura la clave `npassword` -con la `n` del escape pegada delante-, y
    SECRET_KEY_RE, anclado en `(^|[_-])`, no la reconoce como `password`. El secreto
    quedaba invisible justo en el archivo donde mas probable es que aparezca.

    Decodificar el JSON NO lo arregla: `\\n` dentro de la cadena es un escape de printf,
    asi que json.loads devuelve barra y `n`, los mismos dos caracteres. Lo que hace falta
    es tratar la secuencia de escape como el separador que representa. Se sustituye por un
    espacio, no por un salto, para que los numeros de linea sigan siendo los del archivo.
    """
    normalizado = ESCAPE_SEQUENCE_RE.sub(" ", text)
    if normalizado != text:
        scan_lines(path, normalizado, findings, include_private_ips=include_private_ips)


# Toda alternativa de SECRET_KEY_RE contiene una de estas formas: si una linea no tiene
# ninguna (sin distinguir mayusculas), su clave no puede ser secreta. `key` a secas no
# basta como filtro: aparece en casi todo JSON y no descartaba nada.
SECRET_KEY_WORDS = (
    "token", "secret", "password",
    "apikey", "api_key", "api-key", "privatekey", "private_key", "private-key",
)
# Literal fijo que cada patron de token exige (son sensibles a mayusculas): si no esta en el
# texto, el patron no puede casar y ni siquiera se ejecuta la regex.
TOKEN_PREFIX_LITERALS = ("ghp_", "glpat-", "sk-")
HIGH_PRECISION_LITERALS = {
    "aws_access_key": "AKIA",
    "private_key_block": "-----BEGIN ",
    "slack_token": "xox",
    "google_api_key": "AIza",
}


def scan_lines(path: Path, text: str, findings: list[str], *, include_private_ips: bool) -> None:
    # Prefiltro sobre el texto entero (2026-11-07): ningun patron de linea cruza un salto
    # (sus clases no admiten separadores de linea) ni usa ^/$, asi que si no casa en el texto
    # no casa en ninguna linea. Mismos hallazgos y en el mismo orden; el escaneo del repo
    # bajo de ~30 s a pocos segundos porque antes eran 7,9 millones de busquedas por corrida.
    check_prefix = any(lit in text for lit in TOKEN_PREFIX_LITERALS) and TOKEN_PREFIX_RE.search(text) is not None
    precise = [
        (name, pattern)
        for name, pattern in HIGH_PRECISION_TOKEN_RES.items()
        if HIGH_PRECISION_LITERALS[name] in text and pattern.search(text)
    ]
    check_ip = include_private_ips and PRIVATE_IP_RE.search(text) is not None
    lowered = text.lower()
    check_tailnet_host = include_private_ips and ".ts.net" in lowered and TAILNET_HOST_RE.search(text) is not None
    check_assignment = path.suffix != ".py" and any(word in lowered for word in SECRET_KEY_WORDS)
    if not (check_prefix or precise or check_ip or check_tailnet_host or check_assignment):
        return
    for idx, line in enumerate(text.splitlines(), start=1):
        if check_prefix and TOKEN_PREFIX_RE.search(line):
            findings.append(f"{display_path(path)}:{idx}: token literal")
        for name, pattern in precise:
            if pattern.search(line):
                findings.append(f"{display_path(path)}:{idx}: {name} literal")
        if check_ip and PRIVATE_IP_RE.search(line):
            findings.append(f"{display_path(path)}:{idx}: private ip literal")
        if check_tailnet_host and TAILNET_HOST_RE.search(line):
            findings.append(f"{display_path(path)}:{idx}: tailnet hostname literal")
        if not check_assignment:
            continue
        lowered_line = line.lower()
        if not any(word in lowered_line for word in SECRET_KEY_WORDS):
            continue
        match = ASSIGNMENT_RE.search(line)
        if not match:
            continue
        if path.suffix == ".py":
            continue
        key = match.group("key")
        if SECRET_KEY_RE.search(key) and looks_literal(match.group("value")):
            findings.append(f"{display_path(path)}:{idx}:{key}: secret literal")


def scan_text(path: Path, text: str, *, include_private_ips: bool = False) -> list[str]:
    findings: list[str] = []
    if path.suffix == ".json":
        try:
            scan_json_value(path, json.loads(text), (), findings)
        except json.JSONDecodeError:
            pass
    scan_lines(path, text, findings, include_private_ips=include_private_ips)
    scan_unescaped(path, text, findings, include_private_ips=include_private_ips)
    # Un mismo secreto puede aparecer en la forma cruda y en la decodificada.
    return list(dict.fromkeys(findings))


def scan_path(path: Path, *, include_private_ips: bool = False) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        # Un fichero ilegible (permisos, borrado en carrera, dispositivo) no puede
        # abortar la corrida entera: antes un PermissionError dentro de
        # memory/qdrant_storage/ mataba el escaner y ninguna ruta posterior se miraba.
        return []
    return scan_text(path, text, include_private_ips=include_private_ips)


def iter_scan_paths(paths: Iterable[Path]) -> list[Path]:
    targets: list[Path] = []
    for path in paths:
        if path.is_dir():
            targets.extend(child.resolve() for child in path.rglob("*") if child.is_file())
        elif path.is_file():
            targets.append(path.resolve())
    return targets


def scan_paths(paths: Iterable[Path], *, include_private_ips: bool = False) -> list[str]:
    findings: list[str] = []
    for path in iter_scan_paths(paths):
        findings.extend(scan_path(path, include_private_ips=include_private_ips))
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect secret literals in penta-agent tracked config/code/docs.")
    parser.add_argument("paths", nargs="*", help="Optional paths to scan instead of default repo targets.")
    parser.add_argument("--include-private-ips", action="store_true", help="also flag RFC1918 private IP literals")
    args = parser.parse_args()

    paths = [Path(item).resolve() for item in args.paths] if args.paths else default_targets()
    findings = scan_paths(paths, include_private_ips=args.include_private_ips)

    if findings:
        for finding in findings:
            print(f"FAIL {finding}")
        return 1
    print("OK: no secret literals detected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
