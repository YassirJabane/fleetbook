#!/usr/bin/env bash
set -euo pipefail

# Backup coerente online di FleetBook (SQLite .backup + media/uploads + configurazioni)
DATA_DIR="${DATA_DIR:-/data}"
MEDIA_DIR="${MEDIA_DIR:-$DATA_DIR/uploads}"
DB_PATH="${DB_PATH:-$DATA_DIR/fleet.db}"
BACKUP_DIR="${BACKUP_DIR:-$DATA_DIR/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"
ENV_FILE="${ENV_FILE:-.env}"
LOG_FILE="${BACKUP_DIR}/backup.log"

mkdir -p "$BACKUP_DIR"

log() {
  local msg="[$(date '+%Y-%m-%d %H:%M:%S')] $1"
  echo "$msg" | tee -a "$LOG_FILE"
}

if [[ ! -f "$DB_PATH" ]]; then
  log "ERRORE: Database non trovato in $DB_PATH"
  exit 1
fi

TS="$(date '+%Y%m%d_%H%M%S')"
STAGE_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGE_DIR"' EXIT

log "Avvio backup coerente da $DB_PATH"

# 1. Backup atomico SQLite tramite comando .backup (sicuro con WAL attivo)
sqlite3 "$DB_PATH" ".timeout 10000" ".backup '$STAGE_DIR/fleet.db'"

# 2. Verifica integrità sul database copiato
INTEGRITY="$(sqlite3 "$STAGE_DIR/fleet.db" "PRAGMA integrity_check;" | tr -d '\r\n')"
if [[ "$INTEGRITY" != "ok" ]]; then
  log "ERRORE: Verifica integrità fallita: $INTEGRITY"
  exit 2
fi
log "Integrità SQLite verificata: OK"

# 3. Copia cartella media/uploads e configurazione se presenti
mkdir -p "$STAGE_DIR/uploads" "$STAGE_DIR/config"
if [[ -d "$MEDIA_DIR" ]]; then
  cp -a "$MEDIA_DIR/." "$STAGE_DIR/uploads/" 2>/dev/null || true
fi
if [[ -f "$ENV_FILE" ]]; then
  cp "$ENV_FILE" "$STAGE_DIR/config/.env"
fi

ARCHIVE_NAME="fleetbook_backup_${TS}.tar.gz"
ARCHIVE_PATH="${BACKUP_DIR}/${ARCHIVE_NAME}"

tar -czf "$ARCHIVE_PATH" -C "$STAGE_DIR" fleet.db uploads config
sha256sum "$ARCHIVE_PATH" > "${ARCHIVE_PATH}.sha256"

log "Archivio creato: $ARCHIVE_PATH ($(du -h "$ARCHIVE_PATH" | cut -f1))"

# 4. Retention automatica
if [[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] && [[ "$RETENTION_DAYS" -gt 0 ]]; then
  find "$BACKUP_DIR" -maxdepth 1 -type f \( -name "fleetbook_backup_*.tar.gz" -o -name "fleetbook_backup_*.tar.gz.sha256" -o -name "scu_logbook_backup_*.tar.gz" -o -name "scu_logbook_backup_*.tar.gz.sha256" \) -mtime "+${RETENTION_DAYS}" -delete
  log "Pulizia backup più vecchi di ${RETENTION_DAYS} giorni completata"
fi

log "Backup completato con successo"
