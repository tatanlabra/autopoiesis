#!/usr/bin/env python3
"""Pure stdlib redaction primitives shared by experience_memory and Layer 3 recall.

Keeping these patterns in a zero-dependency module lets Layer 3 verbatim recall
(`session_recall_layer3.py`) and public companion tools apply the exact same
fail-closed redaction contract without importing the local Qdrant/SQLite stack.
"""
from __future__ import annotations

import re
from typing import Any

# Terminadores de valor: ademas de espacio y puntuacion, el backtick y la barra de una
# tabla Markdown (`| \`id-token: write\` |` no debe leerse como secreto).
# P1 + P10: sin prefijo cuadrático y sufijo acotado a {1,32} (O(n) garantizado incluso en 16 KB de `token-` repetido);
# excluye solo sufijos estrictos de conteo/política (NO header/field/name); cubre *_pwd y comillas pegadas en mysql -p'...'.
_NON_SECRET_META_SUFFIX = (
    r"(?:count|counts|budget|limit|limits|policy|policies|length|len|size|total|rate|ratio|"
    r"metric|metrics|stats|mode|status|check|scan|scanner|guard|type|kind|format|schema|"
    r"version|flag|enabled|disabled|usage|window|cost)"
)
_SECRET_KEY_SUFFIX = (
    rf"(?!_?(?:{_NON_SECRET_META_SUFFIX})\b)"
    r"(?:[0-9]{1,4}|(?:hash|key|token|secret|value|val|pwd|pass)|[_-][A-Za-z0-9_-]{1,32})?"
)
SECRET_RE = re.compile(
    rf'(?i)((?:api[_-]?key|private[_-]?key|passphrase|token|secret|password|passwd|[_-]pwd){_SECRET_KEY_SUFFIX})\s*[:=][ \t]*'
    r'(?!(?:read|write|none|true|false|null|\[REDACTED\])[\s,;}\]`|)]|(?:read|write|none|true|false|null|\[REDACTED\])$)[^\s"\'`|]+'
)
# Valor >= 16 caracteres: cubre tokens opacos/JWT/base64 sin marcar prosa como "OAuth Bearer token".
BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._\-]{16,}", re.IGNORECASE)
AUTH_RE = re.compile(
    r"(?i)(authorization[ \t]*[:=][ \t]*)(?:(?:bearer|basic|digest|token|apikey|api-key)[ \t]+)?"
    r"(?!(?:bearer|basic|digest|token|apikey|api-key)\b)[^\s\"'`|]+"
)
# Variantes para el gate de importacion (sensitive_context_matches), no para redaccion agresiva.
SECRET_GATE_RE = re.compile(
    r'(?i)(api[_-]?key|token|secret|password)\s*[:=][ \t]*'
    r'(?!(?:read|write|none|true|false|null)[\s,;}\]`|)]|(?:read|write|none|true|false|null)$)["\']?[^\s"\'`|]{12,}'
)
AUTH_GATE_RE = re.compile(
    r"(?i)(authorization[ \t]*[:=][ \t]*)(?:(?:bearer|basic|digest|token|apikey|api-key)[ \t]+)?"
    r"(?!(?:bearer|basic|digest|token|apikey|api-key)\b)[^\s\"'`|]{16,}"
)
COOKIE_RE = re.compile(r"(?i)(cookie|set-cookie)\s*[:=]\s*[^\s;\"']+")
TOKEN_PREFIX_RE = re.compile(r"\b(?:ghp_|glpat-|sk-)[A-Za-z0-9_\-\.\+/=]{16,}")
RUT_RE = re.compile(r"\b(?:\d{1,2}\.\d{3}\.\d{3}|\d{7,8})-[\dkK]\b")
ENV_PATH_RE = re.compile(r"(?i)(^|\s)([^\s]*\.env(?:\.[^\s]+)?)")
PRIVATE_PATH_RE = re.compile(
    r"(?i)((?:/home/[^/\s]+/|/Users/[^/\s]+/|[A-Za-z]:(?:\\+|/)Users(?:\\+|/)[^\\/\r\n\"']+?(?:\\+|/)))"
    r"(?:\.ssh|\.gnupg|\.config(?:\\+|/)Code(?:\\+|/)User|AppData(?:\\+|/)(?:Roaming|Local)(?:\\+|/)Code(?:\\+|/)User)[^\s\"']*"
)
EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,253}\.[A-Za-z]{2,24}\b")
PRIVATE_IP_RE = re.compile(
    r"(?:\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[0-1])(?:\.\d{1,3}){2}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.\d{1,3}){2})\b(?!/(?:[0-2]?\d|3[01])\b)"
    r"|\bfd7a:115c:a1e0:[0-9a-f:]*[0-9a-f]\b)",
    re.IGNORECASE,
)
TAILNET_HOST_RE = re.compile(r"(?<![A-Za-z0-9._-])[A-Za-z0-9._-]{1,128}\.tail[0-9a-f]{1,32}\.ts\.net\b", re.IGNORECASE)
THINKING_BLOCK_RE = re.compile(r"<thinking>.*?</thinking>", re.IGNORECASE | re.DOTALL)
MAX_REDACTED_TEXT = 2000

DATA_URI_BASE64_RE = re.compile(
    r"(data:[A-Za-z0-9.+/-]*(?:;[A-Za-z0-9_.=-]+)*;base64,)[A-Za-z0-9+/_=-]{16,}"
)

_SECRET_KEYS_PAT = (
    rf"(?:(?:refresh[_-]?token|access[_-]?token|id[_-]?token|api[_-]?key|api[_-]?secret|"
    rf"client[_-]?secret|(?:aws[_-]?)?secret[_-]?access[_-]?key|secret[_-]?key|private[_-]?key|"
    rf"passphrase|password|passwd|[_-]pwd|token|secret|authorization|cookie|set-cookie){_SECRET_KEY_SUFFIX})"
)
ESCAPED_QUOTED_SECRET_RE = re.compile(
    rf'(?i)((?:\\+["\'])?{_SECRET_KEYS_PAT}(?:\\+["\'])?\s*[:=]\s*)(\\+["\'])(?:(?!\2)[^\r\n]){{6,}}\2'
)
QUOTED_SECRET_DQUOTE_RE = re.compile(
    rf'(?i)(["\']?{_SECRET_KEYS_PAT}["\']?\s*[:=]\s*)"(?!\[REDACTED\]")(?:[^"\\\r\n]|\\.)' + r'{6,}"'
)
QUOTED_SECRET_SQUOTE_RE = re.compile(
    rf"(?i)([\"']?{_SECRET_KEYS_PAT}[\"']?\s*[:=]\s*)'(?!\[REDACTED\]')(?:[^'\\\r\n]|\\.)" + r"{6,}'"
)
# Only match genuinely unclosed quoted secrets (never eat closing quotes/braces of valid JSON like {"password": "[REDACTED]"}).
UNCLOSED_QUOTED_SECRET_RE = re.compile(
    rf'((?:\\*["\'])?{_SECRET_KEYS_PAT}(?:\\*["\'])?\s*[:=]\s*\\*")(?![^"\r\n]*")(?!\[REDACTED\])[^\r\n]{{6,}}'
    rf"|((?:\\*['\"])?{_SECRET_KEYS_PAT}(?:\\*['\"])?\s*[:=]\s*\\*')(?![^'\r\n]*')(?!\[REDACTED\])[^\r\n]{{6,}}",
    re.IGNORECASE,
)
PEM_BLOCK_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----[\s\S]*?-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"
)
PEM_TRUNCATED_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----(?:\\n|\s|[A-Za-z0-9+/=])*"
)
JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
DB_URL_PASSWORD_RE = re.compile(
    r"(\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqp|amqps|mssql)://[^/\s:@\"'`]{1,64}:)"
    r"([^/\s@\"'`]{4,128})(@[^\s\"'`]+)",
    re.IGNORECASE,
)
EXTRA_TOKEN_RE = re.compile(
    r"\b(?:github_pat_[A-Za-z0-9_]{20,}|gh[opusr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|"
    r"sk-[A-Za-z0-9_-]{20,}|glpat-[A-Za-z0-9_-]{16,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"
)

# Canonical shared high-precision token table (G3: single source of truth for scanner + redactor).
SHARED_TOKEN_PATTERNS: tuple[tuple[str, tuple[bytes, ...], re.Pattern[str]], ...] = (
    ("github_token", (b"ghp_", b"gho_", b"ghu_", b"ghs_", b"ghr_"), re.compile(r"\bgh[opusr]_[A-Za-z0-9]{20,}\b")),
    ("github_pat", (b"github_pat_",), re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("gitlab_pat", (b"glpat-",), re.compile(r"\bglpat-[A-Za-z0-9_\-\.\+/=]{16,}\b")),
    ("openai_key", (b"sk-",), re.compile(r"\bsk-[A-Za-z0-9_\-\.\+/=]{16,}\b")),
    ("aws_access_key", (b"AKIA", b"ASIA"), re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "private_key_block",
        (b"-----BEGIN",),
        re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----"),
    ),
    ("slack_token", (b"xox",), re.compile(r"\bxox[abprs]-[0-9A-Za-z-]{10,}\b")),
    ("google_api_key", (b"AIza",), re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("jwt_token", (b"eyJ",), JWT_RE),
    ("db_url_password", (b"://",), DB_URL_PASSWORD_RE),
)

_CRED_CLI_TOOLS = (
    r"sshpass|mysql|mysqladmin|mysqldump|mariadb|mariadb-admin|docker\s+login|smbclient|curl|wget|ftp|sftp|redis-cli|mongo|mongosh|psql|ldapsearch|htpasswd|openssl|unzip|7z"
)
# Glued -p/-u only applies to specific CLI tools that accept glued password/user flags
# (avoids false positives on `ls -print`, `find -print`, and `curl -proxy`, while covering mysqladmin/mariadb/docker login/smbclient).
_GLUED_P_CLI_TOOLS = r"sshpass|mysql|mysqladmin|mysqldump|mariadb|mariadb-admin|docker\s+login|smbclient|unzip|7z"
_GLUED_U_CLI_TOOLS = r"mysql|mysqladmin|mysqldump|mariadb|mariadb-admin|smbclient"
GLUED_FLAG_SECRET_RE = re.compile(
    rf"(?:(\b(?i:{_GLUED_P_CLI_TOOLS})\b[^\r\n;|&]{{0,200}}?\s-p)|(\b(?i:{_GLUED_U_CLI_TOOLS})\b[^\r\n;|&]{{0,200}}?\s-u))(?!\[REDACTED\])(?:\"(?:\\.|[^\"\\\r\n])+\"|'[^'\r\n]+'|[^\s\"'`]{{4,}})"
)
SPACED_FLAG_SECRET_RE = re.compile(
    rf"(\b(?i:{_CRED_CLI_TOOLS})\b[^\r\n;|&]{{0,200}}?\s-(?:p|u)[ \t]+)(?!\[REDACTED\])(?:\"(?:\\.|[^\"\\\r\n])+\"|'[^'\r\n]+'|[^\s\"'`\-][^\s\"'`]*)"
)
CLI_LONG_SECRET_RE = re.compile(
    r"(?i)(--(?:password|passwd|pass|token|api-key|secret|user)\s*[= ]\s*)(?:\"(?:\\.|[^\"\\\r\n])+\"|'[^'\r\n]+'|[^\s\"'`]+)"
)
HOME_DIR_RE = re.compile(
    r"(?i)(?:/home/[A-Za-z0-9._-]+|/Users/[A-Za-z0-9._-]+"
    r"|[A-Za-z]:(?:\\+|/)Users(?:\\+|/)[A-Za-z0-9._-]+(?:\s+[A-Za-z0-9._-]+)*(?=(?:\\+|/))"
    r"|[A-Za-z]:(?:\\+|/)Users(?:\\+|/)[A-Za-z0-9._-]+)"
)


def elide_data_uris(text: str) -> str:
    """Ported from huggingface/funes (src/chunk.rs): elide inline base64 data URI payloads before redaction/chunking."""
    if ";base64," not in text:
        return text
    return DATA_URI_BASE64_RE.sub(r"\1[elided]", text)


def redact_strict(raw: Any) -> str:
    """Apply full fail-closed redaction (JSON/YAML quoted secrets, PEM, JWT, DB URLs, CLI flags, home dirs)."""
    text = elide_data_uris(str(raw or ""))
    if "PRIVATE KEY" in text:
        text = PEM_BLOCK_RE.sub("[PEM_PRIVATE_KEY_REDACTED]", text)
        text = PEM_TRUNCATED_RE.sub("[PEM_PRIVATE_KEY_REDACTED]", text)
    if "eyJ" in text:
        text = JWT_RE.sub("[JWT_REDACTED]", text)
    if "://" in text:
        text = DB_URL_PASSWORD_RE.sub(r"\1[REDACTED]\3", text)
    text = EXTRA_TOKEN_RE.sub("[TOKEN_REDACTED]", text)
    has_kv = ":" in text or "=" in text
    if has_kv:
        if '"' in text or "'" in text:
            if "\\" in text:
                text = ESCAPED_QUOTED_SECRET_RE.sub(r"\1\2[REDACTED]\2", text)
            if '"' in text:
                text = QUOTED_SECRET_DQUOTE_RE.sub(r'\1"[REDACTED]"', text)
            if "'" in text:
                text = QUOTED_SECRET_SQUOTE_RE.sub(r"\1'[REDACTED]'", text)
            text = UNCLOSED_QUOTED_SECRET_RE.sub(lambda m: f"{m.group(1) or m.group(2)}[REDACTED]", text)
    if " -p" in text or " -u" in text or "\t-p" in text or "\t-u" in text:
        for _ in range(16):
            updated = GLUED_FLAG_SECRET_RE.sub(lambda m: f"{m.group(1) or m.group(2)}[REDACTED]", text)
            if updated == text:
                break
            text = updated
        for _ in range(16):
            updated = SPACED_FLAG_SECRET_RE.sub(r"\1[REDACTED]", text)
            if updated == text:
                break
            text = updated
    if "--" in text:
        text = CLI_LONG_SECRET_RE.sub(r"\1[REDACTED]", text)
    if has_kv:
        text = SECRET_RE.sub(r"\1=[REDACTED]", text)
        text = AUTH_RE.sub(r"\1[REDACTED]", text)
        text = COOKIE_RE.sub(r"\1=[REDACTED]", text)
    if "bearer" in text.lower():
        text = BEARER_RE.sub("Bearer [REDACTED]", text)
    text = TOKEN_PREFIX_RE.sub("[TOKEN_REDACTED]", text)
    text = RUT_RE.sub("[RUT_REDACTED]", text)
    if "@" in text:
        text = EMAIL_RE.sub("[EMAIL_REDACTED]", text)
    text = PRIVATE_IP_RE.sub("[PRIVATE_IP_REDACTED]", text)
    if ".ts.net" in text.lower():
        text = TAILNET_HOST_RE.sub("<tailnet-host>", text)
    if ".env" in text.lower():
        text = ENV_PATH_RE.sub(r"\1[ENV_PATH_REDACTED]", text)
    text = PRIVATE_PATH_RE.sub(r"\1[PRIVATE_PATH_REDACTED]", text)
    text = HOME_DIR_RE.sub("<home>", text)
    return text


def redact(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value[:50]]
    text = elide_data_uris(str(value))
    # redact-tokens-pem: el registro usa esta función, y scan_secret_literals.py reprueba estos
    # mismos patrones; sin ellos, un comando con una clave de ejemplo dejaba el validador en rojo.
    if "PRIVATE KEY" in text:
        text = PEM_BLOCK_RE.sub("[PEM_PRIVATE_KEY_REDACTED]", text)
        text = PEM_TRUNCATED_RE.sub("[PEM_PRIVATE_KEY_REDACTED]", text)
    if "eyJ" in text:
        text = JWT_RE.sub("[JWT_REDACTED]", text)
    if "://" in text:
        text = DB_URL_PASSWORD_RE.sub(r"\1[REDACTED]\3", text)
    text = EXTRA_TOKEN_RE.sub("[TOKEN_REDACTED]", text)
    if ":" in text or "=" in text:
        text = SECRET_RE.sub(r"\1=[REDACTED]", text)
        text = AUTH_RE.sub(r"\1[REDACTED]", text)
        text = COOKIE_RE.sub(r"\1=[REDACTED]", text)
    if "bearer" in text.lower():
        text = BEARER_RE.sub("Bearer [REDACTED]", text)
    text = TOKEN_PREFIX_RE.sub("[TOKEN_REDACTED]", text)
    text = RUT_RE.sub("[RUT_REDACTED]", text)
    if "@" in text:
        text = EMAIL_RE.sub("[EMAIL_REDACTED]", text)
    text = PRIVATE_IP_RE.sub("[PRIVATE_IP_REDACTED]", text)
    if ".ts.net" in text.lower():
        text = TAILNET_HOST_RE.sub("[TAILNET_HOST_REDACTED]", text)
    if ".env" in text.lower():
        text = ENV_PATH_RE.sub(r"\1[ENV_PATH_REDACTED]", text)
    text = PRIVATE_PATH_RE.sub(r"\1[PRIVATE_PATH_REDACTED]", text)
    if len(text) > MAX_REDACTED_TEXT:
        return text[:MAX_REDACTED_TEXT] + "...[TRUNCATED]"
    return text
