#!/usr/bin/env bash
# Rota logs JSONL de memory/ cuando exceden ROTATE_THRESHOLD lineas.
# Conserva ROTATE_KEEP_MONTHS de archivos comprimidos. Idempotente.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MEMORY="$ROOT/memory"
THRESHOLD="${ROTATE_THRESHOLD:-2000}"
KEEP_MONTHS="${ROTATE_KEEP_MONTHS:-3}"

# Logs candidatos a rotacion (los que crecen sin techo).
TARGETS=(
  "quota-usage.jsonl"
  "model-performance.jsonl"
  "eval-runs.jsonl"
  "agent-model-observations.jsonl"
  "handoff-log.jsonl"
  "subagent-log.jsonl"
  "quality-log.jsonl"
  "experience-events.jsonl"
  "tool-telemetry.jsonl"
  "interaction-metrics.jsonl"
  "dashboard-history.jsonl"
)

cd "$MEMORY"

# Lock global para evitar rotaciones concurrentes
LOCK="$MEMORY/.rotate_memory_logs.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
  echo "rotate_memory_logs: otra instancia activa, salgo"
  exit 0
fi

rotated=0
purged=0
RECEIPT="$MEMORY/rotate-logs-receipt.json"

write_receipt() {
  local rc=$?
  local finished_at tmp passed
  finished_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  if [ "$rc" -eq 0 ]; then passed="true"; else passed="false"; fi
  tmp=$(mktemp "$MEMORY/.rotate-logs-receipt.XXXXXX") || return 0
  chmod 600 "$tmp" 2>/dev/null || true
  printf '{"finished_at":"%s","exit_code":%d,"passed":%s,"rotated":%d,"purged":%d,"threshold":%d}\n' \
    "$finished_at" "$rc" "$passed" "$rotated" "$purged" "$THRESHOLD" > "$tmp"
  mv -f "$tmp" "$RECEIPT"
}
trap write_receipt EXIT

_commit_staging_tx() {
  local f="$1" staging="$2" txfile="$3"
  local archive="" target_sha="" cur_sha=""
  if [ -f "$txfile" ]; then
    archive=$(awk -F= '$1=="archive"{print $2}' "$txfile")
    target_sha=$(awk -F= '$1=="target_sha"{print $2}' "$txfile")
  fi
  if [ -z "$archive" ]; then
    archive="${f}.$(date -u +%Y%m).gz"
  fi
  # Si el .gz ya coincide exactamente con el target_sha de esta transaccion, el mv ya se completo
  if [ -n "$target_sha" ] && [ -f "$archive" ]; then
    cur_sha=$(sha256sum "$archive" | awk '{print $1}')
    if [ "$cur_sha" = "$target_sha" ]; then
      rm -f "$staging" "$txfile" "${archive}.tmp" "${archive}.tmp.gz"
      return 0
    fi
  fi
  # Construir el .gz candidato completo ANTES de mutar $archive y fijar su SHA-256 en $txfile
  (
    umask 077
    if [ -f "$archive" ]; then
      gunzip -c "$archive" > "${archive}.tmp"
      cat "$staging" >> "${archive}.tmp"
      gzip -f "${archive}.tmp"
    else
      gzip -c "$staging" > "${archive}.tmp.gz"
    fi
    target_sha=$(sha256sum "${archive}.tmp.gz" | awk '{print $1}')
    printf 'archive=%s\ntarget_sha=%s\n' "$archive" "$target_sha" > "${txfile}.tmp"
    mv -f "${txfile}.tmp" "$txfile"
    mv -f "${archive}.tmp.gz" "$archive"
  )
  [ "$f" = "tool-telemetry.jsonl" ] && chmod 600 "$archive" 2>/dev/null || true
  rm -f "$staging" "$txfile"
}

for f in "${TARGETS[@]}"; do
  [ -f "$f" ] || [ -f ".${f}.rotating" ] || continue
  file_lock="$MEMORY/.${f}.lock"
  staging="$MEMORY/.${f}.rotating"
  txfile="$MEMORY/.${f}.rotate-tx"

  exec 8>"$file_lock"
  flock -x 8
  # Recuperacion idempotente ante caida previa (incluso tras cambio de mes o entre mv y rm)
  if [ -f "$staging" ]; then
    _commit_staging_tx "$f" "$staging" "$txfile"
  fi
  if [ ! -f "$f" ]; then
    exec 8>&-
    continue
  fi
  lines=$(wc -l < "$f" | tr -d ' ')
  if [ "$lines" -le "$THRESHOLD" ]; then
    exec 8>&-
    continue
  fi
  ts=$(date -u +%Y%m)
  archive="${f}.${ts}.gz"
  orig_mode=$(stat -c '%a' "$f" 2>/dev/null || echo "600")
  [ "$f" = "tool-telemetry.jsonl" ] && orig_mode="600"
  (
    umask 077
    printf 'archive=%s\ntarget_sha=\n' "$archive" > "${txfile}.tmp"
    mv -f "${txfile}.tmp" "$txfile"
  )
  mv -f "$f" "$staging"
  # Crear $f solo si no existe (set -C / O_EXCL): jamas trunca si un escritor legacy lo creo entre mv y aqui
  if (set -C; umask 077; : > "$f") 2>/dev/null; then
    chmod "$orig_mode" "$f" 2>/dev/null || true
  fi
  _commit_staging_tx "$f" "$staging" "$txfile"
  exec 8>&-
  echo "rotated $f -> $archive (${lines} lineas archivadas)"
  rotated=$((rotated + 1))
done

# Limpieza de archivos antiguos: conservar solo ultimos KEEP_MONTHS meses
# Anclar al dia 01 del mes UTC evita desbordamiento en dias 29-31 (p.ej. dic 31 - 3m -> oct 01)
cutoff=$(date -u -d "$(date -u +%Y-%m-01) -${KEEP_MONTHS} months" +%Y%m 2>/dev/null || \
         date -u -v1d -v-"${KEEP_MONTHS}"m +%Y%m 2>/dev/null || echo "000000")
purged=0
for archive in *.jsonl.*.gz; do
  [ -f "$archive" ] || continue
  yyyymm=$(echo "$archive" | sed -E 's/.*\.([0-9]{6})\.gz$/\1/')
  [[ "$yyyymm" =~ ^[0-9]{6}$ ]] || continue
  if [ "$yyyymm" -lt "$cutoff" ]; then
    base_jsonl="${archive%.${yyyymm}.gz}"
    purge_lock="$MEMORY/.${base_jsonl}.lock"
    exec 7>"$purge_lock"
    flock -x 7
    rm -f "$archive"
    exec 7>&-
    echo "purged $archive (mas de ${KEEP_MONTHS} meses)"
    purged=$((purged + 1))
  fi
done

echo "rotate_memory_logs: rotados=${rotated}, purgados=${purged}, threshold=${THRESHOLD}"
