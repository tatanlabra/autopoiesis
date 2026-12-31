#!/usr/bin/env python3
"""Registrador liviano y fail-closed de telemetria PostToolUse para Codex y Agy.

Caracteristicas de diseño:
- 100 % biblioteca estandar de Python (sin importar experience_memory.py, p95 < 100 ms).
- Fail-closed sobre los datos persistidos: listas permitidas estrictas para ejecutables,
  subcomandos, nombres de herramienta, servidores/herramientas MCP y repositorios conocidos;
  IDs opacos (SHA-256), nunca argumentos libres, codigo inline, stdout crudo ni secretos.
- Tolerante a fallos respecto del agente: jamas interfiere con permisos, plan-board ni el
  resultado de la herramienta; ante error o contencion de lock (> 40 ms), registra el drop
  bajo lock atomico y sale con codigo 0 (imprimiendo '{}' para Antigravity).
- Escribe en memory/tool-telemetry.jsonl (permisos 0600) usando el mismo lock por archivo
  (.tool-telemetry.jsonl.lock) que scripts/rotate_memory_logs.sh.
"""

from __future__ import annotations

try:
    import fcntl
except ImportError:  # Windows native (no POSIX fcntl)
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]
import hashlib
import json
import os
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any

POLICY_VERSION = "v3_penta"
DEFAULT_ROOT = Path(__file__).resolve().parents[1]
LOCK_BUDGET_S = 0.040  # 40 ms maximo de espera para preservar p95 < 100 ms

SAFE_BINARIES = frozenset({
    "agent-browser", "agy", "awk", "bash", "bundle", "cargo", "cat", "cd", "chmod",
    "claude", "cmp", "codex", "cp", "curl", "d2", "diff", "duckdb", "fd",
    "find", "flock", "git", "go", "grep", "gunzip", "gzip", "head", "jq",
    "journalctl", "julia", "ls", "make", "mkdir", "mv", "node", "npm",
    "pacman", "pdfinfo", "pnpm", "pytest", "python", "python3", "rg", "rm",
    "rsvg-convert", "rsync", "ruby", "rustc", "Rscript", "sed", "sh", "sort",
    "ssh", "stat", "systemctl", "tail", "tar", "uniq", "uv", "wc",
})

SAFE_SUBCOMMANDS: dict[str, frozenset[str]] = {
    "git": frozenset({"status", "diff", "log", "show", "branch", "rev-parse", "add", "commit", "fetch", "pull", "push", "merge", "rebase", "stash", "tag", "worktree", "check-ignore", "ls-files", "blame"}),
    "cargo": frozenset({"build", "check", "test", "clippy", "fmt", "run", "clean", "metadata", "bench"}),
    "systemctl": frozenset({"status", "is-active", "is-enabled", "list-timers", "list-units", "show", "cat", "failed"}),
    "bundle": frozenset({"exec", "check", "info", "list"}),
    "npm": frozenset({"test", "run", "ci", "ls", "audit"}),
    "pnpm": frozenset({"test", "run", "ls", "audit"}),
    "uv": frozenset({"run", "sync", "pip", "venv", "version"}),
    "agent-browser": frozenset({"open", "get", "read", "snapshot", "click", "fill", "press", "screenshot", "pdf", "eval", "close", "doctor", "skills"}),
    "codex": frozenset({"exec", "login", "status", "version"}),
    "claude": frozenset({"version", "mcp", "doctor"}),
    "duckdb": frozenset({"version"}),
}

SAFE_TOOL_NAMES = frozenset({
    "Bash", "Read", "Write", "Edit", "MultiEdit", "Glob", "Grep", "WebFetch", "WebSearch",
    "run_command", "read_file", "write_file", "edit_file", "replace_file_content",
    "multi_replace_file_content", "view_file", "view_file_outline", "call_mcp_tool",
    "manage_task", "search_web", "update_steps", "ask_question",
    "shell", "shell_command", "exec", "exec_command", "functions.exec", "apply_patch",
})

SAFE_MCP_SERVERS = frozenset({
    "plan-board", "experience-memory", "decision-gate", "codex", "ideas-rag",
    "paper-search", "bibliography-apa", "PLAYWRIGHT_LOCAL",
})

SAFE_MCP_TOOLS = frozenset({
    "plan_update", "plan_status", "plan_export", "plan_close_table",
    "recall_experience", "recall_evidence", "propose_memory", "experience_status",
    "codex", "codex-reply", "raise_decision", "list_decisions", "checkpoint_decisions",
    "recall_ideas", "get_idea_evidence", "ideas_status",
    "search_papers", "get_verified_abstract", "resolve_open_access", "download_open_access",
    "format_apa", "append_apa_bibliography", "health",
})

SAFE_REPO_BUCKETS = frozenset({
    "penta-agent", "demo-app", "docs-site",
})
_SAFE_BUCKET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def safe_repo_buckets() -> frozenset[str]:
    """Return allowlisted repo buckets, overridable via PENTA_SAFE_REPO_BUCKETS (comma-separated)."""
    raw = os.environ.get("PENTA_SAFE_REPO_BUCKETS")
    if raw is None:
        return SAFE_REPO_BUCKETS
    custom = {
        tok.strip()
        for tok in raw.split(",")
        if tok.strip() and _SAFE_BUCKET_RE.fullmatch(tok.strip())
    }
    return frozenset(custom)

SAFE_WRAPPERS = frozenset({"env", "time", "timeout", "nice", "nohup", "command", "builtin", "exec", "sudo"})
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")

SECRET_PATTERNS = (
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"),
    re.compile(r"\b(?:Bearer|Token)\s+[A-Za-z0-9._-]{10,}\b", re.IGNORECASE),
    re.compile(r"(?:API_KEY|SECRET|PASSWORD|PASSWD|TOKEN|CREDENTIAL)\s*[:=]\s*\S+", re.IGNORECASE),
    re.compile(r"--(?:user|password|passwd|token|api-key|secret)\s*[= ]\s*\S+", re.IGNORECASE),
    re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----"),
    re.compile(r"(?:^|\s)-(?:p|u)\S{4,}"),
    re.compile(r"\b\d{1,2}\.?\d{3}\.?\d{3}-[\dkK]\b"),
)

EXIT_CODE_RE = re.compile(
    r"(?:Command exited with code|Process exited with code|Exit code:?|exit_code[\"']?\s*[:=])\s*(-?\d+)",
    re.IGNORECASE,
)


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def contains_secret(text: str | None) -> bool:
    if not text:
        return False
    return any(p.search(text) for p in SECRET_PATTERNS)


def opaque_hash(prefix: str, value: str, length: int = 16) -> str:
    if not value:
        return ""
    return f"{prefix}-{hashlib.sha256(value.encode('utf-8')).hexdigest()[:length]}"


def sanitize_tool_name(raw_name: Any) -> str:
    s = str(raw_name or "").strip()
    if s in SAFE_TOOL_NAMES:
        return s
    return "other_tool"


def sanitize_command_allowlist(raw_cmd: str | None) -> tuple[str | None, bool]:
    """Devuelve (firma_en_lista_permitida, secret_detected)."""
    if not raw_cmd or not isinstance(raw_cmd, str):
        return None, False
    cleaned = raw_cmd.strip()
    if not cleaned:
        return None, False
    if contains_secret(cleaned):
        return "[redacted:secret]", True

    first_line = cleaned.splitlines()[0].strip()
    segments = [s.strip() for s in re.split(r"\s*(?:&&|\|\||;|\|)\s*", first_line) if s.strip()]
    first_seg = ""
    for seg in segments:
        toks = seg.split()
        if toks and toks[0] == "cd":
            continue
        first_seg = seg
        break
    if not first_seg:
        return ("cd", False) if segments else (None, False)
    tokens = first_seg.split()

    binary: str | None = None
    subcmd: str | None = None
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        base = Path(tok).name if "/" in tok else tok
        if base in SAFE_WRAPPERS:
            idx += 1
            if base == "timeout" and idx < len(tokens) and re.fullmatch(r"\d+[smhd]?", tokens[idx]):
                idx += 1
            continue
        binary = base if base in SAFE_BINARIES else "other"
        idx += 1
        break

    if binary is None:
        return None, False

    allowed_subs = SAFE_SUBCOMMANDS.get(binary)
    if allowed_subs and idx < len(tokens):
        cand = tokens[idx]
        if cand in allowed_subs:
            subcmd = cand

    return (f"{binary} {subcmd}" if subcmd else binary), False


def safe_repo_scope(cwd: str | None) -> str:
    """Devuelve solo un bucket autorizado o un hash opaco tras resolver symlinks."""
    if not cwd or not isinstance(cwd, str):
        return ""
    try:
        cur = Path(cwd).expanduser().resolve(strict=False)
    except OSError:
        return ""
    resolved_str = str(cur)
    if contains_secret(cwd) or contains_secret(resolved_str):
        return "repo:redacted"
    name = cur.name
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            name = candidate.name
            break
    if name in safe_repo_buckets():
        return name
    if not name:
        return ""
    return opaque_hash("repo", resolved_str, 10)


def parse_exit_code_from_text(text: str | None) -> int | None:
    if not text or not isinstance(text, str):
        return None
    m = EXIT_CODE_RE.search(text[:1500])
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def make_event_id(agent: str, session_id: str, tool_use_id: str, step_idx: Any, tool_name: str) -> str:
    # Exigir identidad por invocacion (tool_use_id o step_idx); si falta, generar UUID unico
    has_invocation_id = bool(tool_use_id) or (step_idx is not None and str(step_idx) != "")
    if not has_invocation_id:
        import uuid

        return "evt-" + uuid.uuid4().hex[:24]
    raw = f"{agent}|{session_id}|{tool_use_id}|{step_idx}|{tool_name}"
    return "evt-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def adapt_agy_payload(payload: dict[str, Any]) -> dict[str, Any]:
    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    raw_tool_name = str(tool_call.get("name") or payload.get("tool_name") or "").strip()
    tool_name = sanitize_tool_name(raw_tool_name)
    raw_tool_use_id = str(tool_call.get("id") or payload.get("tool_use_id") or "").strip()
    raw_session_id = str(payload.get("conversationId") or payload.get("session_id") or "").strip()
    step_idx = payload.get("stepIdx")
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}

    cmd_sig: str | None = None
    secret_detected = False
    strategy_key = f"tool:{tool_name.lower()}"

    if tool_name == "run_command":
        raw_cmd = args.get("CommandLine") or args.get("command")
        cmd_sig, secret_detected = sanitize_command_allowlist(raw_cmd if isinstance(raw_cmd, str) else None)
        strategy_key = f"exec:{cmd_sig or 'unknown'}"
    elif tool_name == "call_mcp_tool":
        srv_raw = str(args.get("ServerName") or "").strip()
        tn_raw = str(args.get("ToolName") or "").strip()
        srv = srv_raw if srv_raw in SAFE_MCP_SERVERS else "other_server"
        tn = tn_raw if tn_raw in SAFE_MCP_TOOLS else "other_mcp_tool"
        strategy_key = f"mcp:{srv}:{tn}"

    err = payload.get("error")
    has_error = bool(err)
    err_text = json.dumps(err, ensure_ascii=False) if isinstance(err, (dict, list)) else str(err or "")
    exit_code = parse_exit_code_from_text(err_text) if has_error else None

    if has_error:
        status = "timeout" if (exit_code == 124 or "timeout" in err_text.lower()) else "failure"
    elif tool_name == "run_command":
        status = "unknown"
    else:
        status = "success"

    cwd = payload.get("cwd") or payload.get("workspacePath") or ""
    event_id = make_event_id("agy", raw_session_id, raw_tool_use_id, step_idx, tool_name)
    return {
        "event_id": event_id,
        "timestamp": utc_now(),
        "policy_version": POLICY_VERSION,
        "agent": "agy",
        "provider": "google",
        "model": "",
        "role": "integrator",
        "transport": "agy_hook",
        "via": "hook",
        "source": "agy_hook:post-tool-use",
        "session_id": opaque_hash("ses", raw_session_id, 16),
        "tool_use_id": opaque_hash("tu", raw_tool_use_id, 16),
        "tool_name": tool_name,
        "strategy_key": strategy_key[:96],
        "command": None,
        "command_signature": cmd_sig,
        "task": None,
        "reason": None,
        "status": status,
        "exit_code": exit_code,
        "tool_duration_ms": None,
        "repo_scope": safe_repo_scope(str(cwd)),
        "secret_detected": secret_detected,
        "operational_usage": True,
        "measurement_kind": "operational_hook",
    }


def adapt_codex_payload(payload: dict[str, Any]) -> dict[str, Any]:
    raw_tool_name = str(payload.get("tool_name") or "").strip()
    tool_name = sanitize_tool_name(raw_tool_name)
    raw_tool_use_id = str(payload.get("tool_use_id") or payload.get("call_id") or "").strip()
    raw_session_id = str(payload.get("session_id") or payload.get("thread_id") or "").strip()
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    tool_resp = payload.get("tool_response")

    raw_cmd: str | None = None
    if isinstance(tool_input.get("command"), str):
        raw_cmd = tool_input.get("command")
    elif isinstance(tool_input.get("cmd"), str):
        raw_cmd = tool_input.get("cmd")
    elif isinstance(tool_input.get("command"), list):
        raw_cmd = " ".join(str(x) for x in tool_input["command"])

    cmd_sig, secret_detected = sanitize_command_allowlist(raw_cmd)
    if cmd_sig:
        strategy_key = f"exec:{cmd_sig}"
    elif tool_name == "functions.exec":
        strategy_key = "exec:functions.exec"
    else:
        strategy_key = f"tool:{tool_name.lower()}"

    exit_code: int | None = None
    dur_ms: int | None = None
    status = "unknown"

    if isinstance(tool_resp, dict):
        rc = tool_resp.get("exit_code")
        if isinstance(rc, int) and not isinstance(rc, bool):
            exit_code = rc
        dm = tool_resp.get("duration_ms")
        if isinstance(dm, (int, float)) and not isinstance(dm, bool) and dm >= 0:
            dur_ms = int(dm)
        if exit_code is None:
            for k in ("stdout", "stderr", "output", "error"):
                val = tool_resp.get(k)
                if isinstance(val, str):
                    parsed = parse_exit_code_from_text(val)
                    if parsed is not None:
                        exit_code = parsed
                        break
        if tool_resp.get("timed_out") is True or exit_code == 124:
            status = "timeout"
        elif tool_resp.get("is_error") is True or payload.get("error"):
            status = "failure"
        elif exit_code is not None:
            status = "success" if exit_code == 0 else "failure"
    elif isinstance(tool_resp, str):
        exit_code = parse_exit_code_from_text(tool_resp)
        if exit_code == 124:
            status = "timeout"
        elif exit_code is not None:
            status = "success" if exit_code == 0 else "failure"
    elif payload.get("error"):
        err_text = str(payload.get("error"))
        exit_code = parse_exit_code_from_text(err_text)
        status = "timeout" if (exit_code == 124 or "timeout" in err_text.lower()) else "failure"

    cwd = str(payload.get("cwd") or tool_input.get("cwd") or "")
    event_id = make_event_id("codex", raw_session_id, raw_tool_use_id, "", tool_name)
    return {
        "event_id": event_id,
        "timestamp": utc_now(),
        "policy_version": POLICY_VERSION,
        "agent": "codex",
        "provider": "openai",
        "model": "",
        "role": "peer",
        "transport": "codex_hook",
        "via": "hook",
        "source": "codex_hook:post-tool-use",
        "session_id": opaque_hash("ses", raw_session_id, 16),
        "tool_use_id": opaque_hash("tu", raw_tool_use_id, 16),
        "tool_name": tool_name,
        "strategy_key": strategy_key[:96],
        "command": None,
        "command_signature": cmd_sig,
        "task": None,
        "reason": None,
        "status": status,
        "exit_code": exit_code,
        "tool_duration_ms": dur_ms,
        "repo_scope": safe_repo_scope(cwd),
        "secret_detected": secret_detected,
        "operational_usage": True,
        "measurement_kind": "operational_hook",
    }


def _try_lock_exclusive(fd: int) -> None:
    """Acquire a non-blocking exclusive file lock (POSIX fcntl, Windows msvcrt, or no-op fallback)."""
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    if msvcrt is not None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise BlockingIOError(str(exc)) from exc


def _unlock_fd(fd: int) -> None:
    """Release file lock acquired by _try_lock_exclusive."""
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return
    if msvcrt is not None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def _bump_drop_counter(memory_dir: Path, reason: str) -> None:
    drop_path = memory_dir / ".tool-telemetry-drops.json"
    lock_path = memory_dir / ".tool-telemetry-drops.lock"
    lock_fd: int | None = None
    try:
        memory_dir.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        _try_lock_exclusive(lock_fd)
        cur: dict[str, int] = {}
        if drop_path.is_file():
            data = json.loads(drop_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cur = {str(k): int(v) for k, v in data.items() if isinstance(v, int)}
        cur[reason] = cur.get(reason, 0) + 1
        tmp = memory_dir / f".tool-telemetry-drops.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(cur, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, drop_path)
    except Exception:
        pass
    finally:
        if lock_fd is not None:
            try:
                _unlock_fd(lock_fd)
            except OSError:
                pass
            os.close(lock_fd)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        n = os.write(fd, view[written:])
        if n <= 0:
            raise OSError("short write")
        written += n


def append_telemetry_locked(target_path: Path, record: dict[str, Any], budget_s: float = LOCK_BUDGET_S) -> bool:
    """Anexa en target_path (0600) usando lock compartido por archivo con presupuesto acotado."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target_path.parent / f".{target_path.name}.lock"
    deadline = time.monotonic() + max(0.005, budget_s)
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        while True:
            try:
                _try_lock_exclusive(lock_fd)
                acquired = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    _bump_drop_counter(target_path.parent, "lock_timeout")
                    return False
                time.sleep(0.004)
        line = (json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        fd = os.open(str(target_path), os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        try:
            _write_all(fd, line)
        finally:
            os.close(fd)
        return True
    finally:
        if acquired:
            try:
                _unlock_fd(lock_fd)
            except OSError:
                pass
        os.close(lock_fd)


def adapt_claude_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Adapt Claude Code PostToolUse / PostToolUseFailure hook JSON payload with fail-closed allowlists."""
    raw_tool_name = str(payload.get("tool_name") or "").strip()
    tool_name = sanitize_tool_name(raw_tool_name)
    raw_tool_use_id = str(payload.get("tool_use_id") or payload.get("call_id") or "").strip()
    raw_session_id = str(payload.get("session_id") or "").strip()
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    tool_resp = payload.get("tool_response")

    raw_cmd: str | None = None
    if isinstance(tool_input.get("command"), str):
        raw_cmd = tool_input.get("command")
    elif isinstance(tool_input.get("cmd"), str):
        raw_cmd = tool_input.get("cmd")

    cmd_sig: str | None = None
    secret_detected = False
    strategy_key = f"tool:{tool_name.lower()}"
    if tool_name in ("Bash", "exec_command", "run_command", "shell") or raw_cmd is not None:
        cmd_sig, secret_detected = sanitize_command_allowlist(raw_cmd)
        strategy_key = f"exec:{cmd_sig or 'unknown'}"
    elif tool_name.startswith("mcp__"):
        parts = tool_name.split("__")
        srv = parts[1] if len(parts) > 1 and parts[1] in SAFE_MCP_SERVERS else "other_server"
        tn = parts[2] if len(parts) > 2 and parts[2] in SAFE_MCP_TOOLS else "other_mcp_tool"
        strategy_key = f"mcp:{srv}:{tn}"

    raw_hook_event = str(payload.get("hook_event_name") or "PostToolUse").strip()
    hook_event = raw_hook_event if raw_hook_event in ("PostToolUse", "PostToolUseFailure") else "other_hook_event"
    err_field = payload.get("error")
    is_failure = hook_event == "PostToolUseFailure" or bool(err_field) or (
        isinstance(tool_resp, dict) and tool_resp.get("is_error") is True
    )
    if is_failure:
        err_text = str(err_field or "")
        status = "timeout" if ("timed out" in err_text.lower() or "timeout" in err_text.lower()) else "failure"
    else:
        status = "success"

    cwd = payload.get("cwd") or ""
    event_id = make_event_id("claude", raw_session_id, raw_tool_use_id, None, tool_name)
    return {
        "event_id": event_id,
        "timestamp": utc_now(),
        "policy_version": POLICY_VERSION,
        "agent": "claude",
        "provider": "anthropic",
        "model": "",
        "role": "integrator",
        "transport": "claude_hook",
        "via": "hook",
        "source": f"claude_hook:{hook_event.lower()}",
        "session_id": opaque_hash("ses", raw_session_id, 16),
        "tool_use_id": opaque_hash("tu", raw_tool_use_id, 16),
        "tool_name": tool_name,
        "strategy_key": strategy_key[:96],
        "command": None,
        "command_signature": cmd_sig,
        "task": None,
        "reason": None,
        "status": status,
        "exit_code": None,
        "tool_duration_ms": None,
        "repo_scope": safe_repo_scope(str(cwd)),
        "secret_detected": secret_detected,
        "operational_usage": True,
        "measurement_kind": "operational_hook",
    }


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    agent = ""
    root = DEFAULT_ROOT
    lock_budget_ms = 40
    i = 0
    while i < len(raw_argv):
        tok = raw_argv[i]
        if tok == "--agent" and i + 1 < len(raw_argv):
            agent = raw_argv[i + 1]
            i += 2
        elif tok == "--root" and i + 1 < len(raw_argv):
            root = Path(raw_argv[i + 1])
            i += 2
        elif tok == "--lock-budget-ms" and i + 1 < len(raw_argv):
            lock_budget_ms = int(raw_argv[i + 1])
            i += 2
        else:
            i += 1
    if agent not in ("codex", "agy", "claude"):
        return 2

    try:
        raw = sys.stdin.read()
        if raw.strip():
            payload = json.loads(raw)
            if isinstance(payload, dict):
                if agent == "agy":
                    record = adapt_agy_payload(payload)
                elif agent == "claude":
                    record = adapt_claude_payload(payload)
                else:
                    record = adapt_codex_payload(payload)
                target = root / "memory" / "tool-telemetry.jsonl"
                append_telemetry_locked(target, record, budget_s=max(5, lock_budget_ms) / 1000.0)
    except Exception:
        _bump_drop_counter(root / "memory", f"{agent}_parse_or_io_error")

    if agent == "agy":
        sys.stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
