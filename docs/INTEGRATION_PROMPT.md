# Agent-Assisted Integration Guide (`Autopoiesis v3.4`)

Want to bring Autopoiesis into an existing project without rewriting your workflow or risking your agent rules? This guide lets your coding agent (**Claude Code**, **Codex**, **Antigravity**, **Cursor**, or **GitHub Copilot**) install only the pieces you actually need—previewing every file before writing anything and verifying the install with real smoke tests.

## How Adoption Works in 3 Plain Steps

1. **Start small (choose Level 1, 2, or 3):** Level 1 adds a safety net (secret scanning + checking for unfinished work before closing a task); Level 2 adds append-only memory that remembers both active rules and dead ends in under 2 KB; Level 3 adds local tool telemetry and 95% confidence-interval checks for comparing models.
2. **Preview first (`--dry-run` is the default):** running `scripts/init_workspace.py` without `--apply` writes **zero files**. It prints the exact files that would be copied into `<your-repo>/.autopoiesis/`, flags any collisions, and previews the delimited block for your `AGENTS.md` / `CLAUDE.md` / `GEMINI.md`.
3. **Apply, verify, and keep an easy exit:** `--apply --verify` installs everything inside `.autopoiesis/` and runs an end-to-end check without creating `__pycache__`. If you ever change your mind, reversing the install takes two clear steps.

## Progressive Adoption Levels

Choose the smallest level that solves a real problem in your workspace:

| Level | What It Installs (inside `<your-repo>/.autopoiesis/`) | Best For | External Dependencies |
|---:|---|---|---|
| **Level 1** | `scan_secret_literals.py`, `redaction_primitives.py`, `closeout_tree_guard.py` | Fail-closed secret scanning before commits + deterministic DAG closeout validation | **None** (Python 3.11+ stdlib) |
| **Level 2** | Level 1 + `anti_funes_shadow.py`, `memory_blocks_compiler.py` | Append-only bi-temporal SQLite memory (`t_valid` + `t_tx`) + bounded `<= 2,048 B` active startup card (`0` LLM calls) | **None** (Python 3.11+ stdlib) |
| **Level 3** | Level 2 + `record_tool_telemetry.py`, `query_telemetry.py`, `telemetry_provenance.py`, `model_self_diagnosis.py`, `specs/telemetry-views.sql`, `examples/hooks-telemetry-template.json` | Tool telemetry logging, Claude/Codex hook wiring, and paired 95% CI model evaluation | Python 3.11+ stdlib (`duckdb` optional for SQL views) |

> **2-step rollback guarantee:** Everything is installed inside `<your-repo>/.autopoiesis/`. To revert: (1) back up `.autopoiesis/memory/` if you want to keep accumulated shadow memory, then delete `.autopoiesis/` (`rm -rf .autopoiesis` on Linux/macOS/WSL2, or `Remove-Item -Recurse -Force .autopoiesis` in Windows PowerShell); (2) remove the optional `<!-- AUTOPOIESIS:START ... --> ... <!-- AUTOPOIESIS:END -->` block from your agent instructions file.

---

## Copy-Paste Integration Prompt (English — Canonical)

Clone `autopoiesis` beside your project (or pass its path), open your coding agent inside **your target repository**, and paste this prompt:

```text
Integrate Autopoiesis (https://github.com/tatanlabra/autopoiesis) into this repository
using a safe, reversible, dry-run-first workflow. Do NOT overwrite my existing agent
rules or project scripts blindly.

Follow these exact steps:
1. Inspect my environment:
   - Detect my OS (Linux, macOS, Windows native, or WSL2) and Python 3.11+ executable.
   - Detect which agent instruction file this repository already uses
     (e.g., AGENTS.md, CLAUDE.md, GEMINI.md, .cursorrules, or .github/copilot-instructions.md).
   - Check whether the `autopoiesis` repository is already cloned locally; if not, ask me
     where to clone it (e.g., a sibling folder `../autopoiesis`).

2. Recommend the lowest useful adoption level based on this repository:
   - Level 1: Brooks Guards (secret scanner + closed DAG closeout guard)
   - Level 2: Level 1 + Anti-Funes bi-temporal SQLite shadow memory (<= 2 KB startup card)
   - Level 3: Level 2 + portable tool telemetry + paired 95% CI model self-diagnosis

3. Preview first (zero mutations):
   Run:
     python <path-to-autopoiesis>/scripts/init_workspace.py \
       --target . --level <1|2|3> --write-agent-rules <detected-rules-file> --json
   Show me the exact dry-run plan (files to copy into `.autopoiesis/`, any detected
   `collisions`, `rules_block_preview`, and whether `.autopoiesis/memory/` should be added
   to `.gitignore`) and wait for my confirmation.

4. Apply and verify only after I confirm:
   Run:
     python <path-to-autopoiesis>/scripts/init_workspace.py \
       --target . --level <1|2|3> --write-agent-rules <detected-rules-file> --apply --verify --json
   Confirm that `verification.ok == true`, verify `git status` shows only expected files
   (no local DB/logs staged), and remind me of the 2-step rollback (delete `.autopoiesis/`
   with `rm -rf .autopoiesis` on POSIX or `Remove-Item -Recurse -Force .autopoiesis` in
   PowerShell after backing up `.autopoiesis/memory/`, plus remove the delimited block in
   the rules file).

Platform rules:
- On Windows native (PowerShell/CMD), use the Python CLIs in `.autopoiesis/scripts/`;
  do NOT invoke POSIX `.sh` wrappers unless running inside WSL2.
- Treat every agent output as an unverified candidate until the external verifier passes.
```

---

<details>
<summary><strong>Versión en español (para lectores de 3cucharadas.cl) — clic para desplegar</strong></summary>

Clona `autopoiesis` junto a tu proyecto, abre tu agente de código (**Claude Code**, **Codex**, **Antigravity** o **Cursor**) dentro de **tu repositorio destino** y pega este prompt:

```text
Integra Autopoiesis (https://github.com/tatanlabra/autopoiesis) en este repositorio
usando un flujo seguro, reversible y con dry-run primero. NO sobreescribas a ciegas
mis reglas existentes ni mis scripts del proyecto.

Sigue exactamente estos pasos:
1. Inspecciona mi entorno:
   - Detecta mi sistema operativo (Linux, macOS, Windows nativo o WSL2) y el ejecutable
     de Python 3.11+.
   - Detecta qué archivo de reglas de agente usa este repositorio
     (por ejemplo, AGENTS.md, CLAUDE.md, GEMINI.md, .cursorrules o .github/copilot-instructions.md).
   - Comprueba si `autopoiesis` ya está clonado localmente; si no, pregúntame dónde
     clonarlo (por ejemplo, en una carpeta hermana `../autopoiesis`).

2. Recomienda el nivel mínimo útil según este repositorio:
   - Nivel 1: Guardias de Brooks (escáner de secretos + guardián DAG de cierre)
   - Nivel 2: Nivel 1 + memoria bi-temporal Anti-Funes en SQLite (tarjeta activa <= 2 KB)
   - Nivel 3: Nivel 2 + telemetría portable + autodiagnóstico pareado con IC 95 %

3. Previsualiza primero (cero escrituras):
   Ejecuta:
     python <ruta-a-autopoiesis>/scripts/init_workspace.py \
       --target . --level <1|2|3> --write-agent-rules <archivo-reglas-detectado> --json
   Muéstrame el plan exacto del dry-run (archivos a copiar en `.autopoiesis/`, cualquier
   colisión en `collisions`, `rules_block_preview` y si conviene añadir `.autopoiesis/memory/`
   a `.gitignore`) y espera mi confirmación.

4. Aplica y verifica solo después de mi confirmación:
   Ejecuta:
     python <ruta-a-autopoiesis>/scripts/init_workspace.py \
       --target . --level <1|2|3> --write-agent-rules <archivo-reglas-detectado> --apply --verify --json
   Confirma que `verification.ok == true`, revisa que `git status` muestre solo los archivos
   esperados (sin bases SQLite ni logs locales en stage) y recuérdame el rollback en 2 pasos
   (respaldar `.autopoiesis/memory/` si corresponde y borrar `.autopoiesis/` con `rm -rf .autopoiesis`
   en POSIX o `Remove-Item -Recurse -Force .autopoiesis` en PowerShell, más quitar el bloque
   delimitado del archivo de reglas).

Reglas de plataforma:
- En Windows nativo (PowerShell/CMD), usa los CLI en Python de `.autopoiesis/scripts/`;
  NO invoques wrappers `.sh` POSIX salvo dentro de WSL2.
- Trata toda salida de agente como candidata no verificada hasta que pase el verificador externo.
```

</details>

---

## Manual Bootstrap (No Agent Required)

### Linux / macOS / WSL2

```bash
git clone https://github.com/tatanlabra/autopoiesis.git ../autopoiesis

# 1. Preview (writes 0 files)
python3 ../autopoiesis/scripts/init_workspace.py --target . --level 2 --write-agent-rules AGENTS.md

# 2. Apply + run end-to-end smoke verification
python3 ../autopoiesis/scripts/init_workspace.py --target . --level 2 --write-agent-rules AGENTS.md --apply --verify
```

### Windows (PowerShell — Native Python 3.11+)

```powershell
git clone https://github.com/tatanlabra/autopoiesis.git ..\autopoiesis

# 1. Preview (writes 0 files)
py -3 ..\autopoiesis\scripts\init_workspace.py --target . --level 2 --write-agent-rules AGENTS.md

# 2. Apply + run end-to-end smoke verification
py -3 ..\autopoiesis\scripts\init_workspace.py --target . --level 2 --write-agent-rules AGENTS.md --apply --verify
```

Recommended `.gitignore` addition in your target project so local runtime state stays out of Git:

```gitignore
.autopoiesis/memory/
```
