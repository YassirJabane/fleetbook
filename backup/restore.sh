#!/usr/bin/env bash
set -euo pipefail

# Ripristino sicuro con verifica checksum, conferma esplicita e backup preventivo
DATA_DIR="${DATA_DIR:-/data}"
MEDIA_DIR="${MEDIA_DIR:-$DATA_DIR/uploads}"
DB_PATH="${DB_PATH:-$DATA_DIR/fleet.db}"
BACKUP_DIR="${BACKUP_DIR:-$DATA_DIR/backups}"

AUTO_CONFIRM="false"
ARCHIVE_PATH=""

for arg in "$@"; do
  if [[ "$arg" == "--yes" ]]; then
    AUTO_CONFIRM="true"
  elif [[ -z "$ARCHIVE_PATH" ]]; then
    ARCHIVE_PATH="$arg"
  fi
done

if [[ -z "$ARCHIVE_PATH" ]] || [[ ! -f "$ARCHIVE_PATH" ]]; then
  echo "Uso: $0 <percorso_archivio.tar.gz> [--yes]"
  exit 1
fi

if [[ -f "${ARCHIVE_PATH}.sha256" ]]; then
  echo "Verifica checksum SHA-256..."
  (cd "$(dirname "$ARCHIVE_PATH")" && sha256sum -c "$(basename "${ARCHIVE_PATH}.sha256")")
fi

if [[ "$AUTO_CONFIRM" != "true" ]]; then
  echo "ATTENZIONE: Il ripristino sovrascriverà il database in $DATA_DIR e i file media in $MEDIA_DIR."
  read -r -p "Digita RIPRISTINA per confermare: " CONFIRM
  if [[ "$CONFIRM" != "RIPRISTINA" ]]; then
    echo "Ripristino annullato dall'operatore."
    exit 1
  fi
fi

mkdir -p "$BACKUP_DIR" "$MEDIA_DIR"

# Backup preventivo dei dati attuali prima del ripristino
if [[ -f "$DB_PATH" ]]; then
  PRE_TS="$(date '+%Y%m%d_%H%M%S')"
  PRE_PATH="${BACKUP_DIR}/pre_restore_snapshot_${PRE_TS}.tar.gz"
  PRE_STAGE="$(mktemp -d)"
  sqlite3 "$DB_PATH" ".timeout 10000" ".backup '$PRE_STAGE/fleet.db'" || cp "$DB_PATH" "$PRE_STAGE/fleet.db"
  mkdir -p "$PRE_STAGE/uploads"
  cp -a "$MEDIA_DIR/." "$PRE_STAGE/uploads/" 2>/dev/null || true
  tar -czf "$PRE_PATH" -C "$PRE_STAGE" fleet.db uploads
  rm -rf "$PRE_STAGE"
  echo "Backup preventivo salvato in: $PRE_PATH"
fi

STAGE_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGE_DIR"' EXIT
tar -xzf "$ARCHIVE_PATH" -C "$STAGE_DIR"

if [[ ! -f "$STAGE_DIR/fleet.db" ]]; then
  echo "ERRORE: fleet.db assente nell'archivio"
  exit 2
fi

INTEGRITY="$(sqlite3 "$STAGE_DIR/fleet.db" "PRAGMA integrity_check;" | tr -d '\r\n')"
if [[ "$INTEGRITY" != "ok" ]]; then
  echo "ERRORE: Database nell'archivio corrotto ($INTEGRITY)"
  exit 2
fi

rm -f "${DB_PATH}-wal" "${DB_PATH}-shm"
cp "$STAGE_DIR/fleet.db" "$DB_PATH"

if [[ -d "$STAGE_DIR/uploads" ]]; then
  mkdir -p "$MEDIA_DIR"
  find "$MEDIA_DIR" -mindepth 1 -delete
  cp -a "$STAGE_DIR/uploads/." "$MEDIA_DIR/" 2>/dev/null || true
fi

POST_CHECK="$(sqlite3 "$DB_PATH" "PRAGMA integrity_check;" | tr -d '\r\n')"
echo "Ripristino completato. Verifica integrità post-restore: $POST_CHECK"
