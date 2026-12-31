#!/bin/sh
# Twiggy Genie — PostgreSQL Backup Script (Operational Template)
#
# Uses PostgreSQL-native `pg_dump -Fc` and optional `age`/`gpg` encryption.
# Does NOT embed credentials, does NOT run during app startup, and does NOT
# store plaintext dumps inside the repository.
#
# Scheduling, encrypted off-host upload (e.g. S3/GCS/B2), and retention rotation
# must be configured externally in your production environment.
#
# Required env vars:
#   BACKUP_DIR   Absolute path outside the repository where backups are written.
#   PGDATABASE   Target database name (plus standard libpq PGHOST/PGPORT/PGUSER/PGPASSWORD or PGPASSFILE).
#
# Optional env vars:
#   BACKUP_REQUIRE_ENCRYPTION=true   Fail closed unless AGE_RECIPIENT or GPG_PASSPHRASE_FILE is set (default: true).
#   AGE_RECIPIENT                    Public `age` recipient key (preferred for asymmetric encryption).
#   GPG_PASSPHRASE_FILE              Path to protected file containing GPG AES-256 passphrase.
#
# Never pass passwords on the CLI or echo environment variables.

set -eu

: "${BACKUP_DIR:?BACKUP_DIR must be set to an external directory outside the repository}"
: "${PGDATABASE:?PGDATABASE must be set}"

BACKUP_REQUIRE_ENCRYPTION="${BACKUP_REQUIRE_ENCRYPTION:-true}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BASE_NAME="twiggy_${PGDATABASE}_${TIMESTAMP}.dump"
TMP_DUMP=""

cleanup() {
    if [ -n "${TMP_DUMP}" ] && [ -f "${TMP_DUMP}" ]; then
        rm -f "${TMP_DUMP}"
    fi
}
trap cleanup EXIT INT TERM

mkdir -p "${BACKUP_DIR}"
umask 077

# Refuse writing backups anywhere inside a git working tree (checks all ancestor dirs).
CHECK_DIR="$(cd "${BACKUP_DIR}" && pwd -P)"
while :; do
    if [ -e "${CHECK_DIR}/.git" ]; then
        echo "ERROR: BACKUP_DIR must be outside any git repository." >&2
        exit 1
    fi
    PARENT_DIR="$(dirname "${CHECK_DIR}")"
    if [ "${PARENT_DIR}" = "${CHECK_DIR}" ]; then
        break
    fi
    CHECK_DIR="${PARENT_DIR}"
done

TMP_DUMP="$(mktemp "${BACKUP_DIR}/.tmp_${BASE_NAME}.XXXXXX")"
pg_dump --format=custom --no-owner --no-privileges --file="${TMP_DUMP}" "${PGDATABASE}"

if [ ! -s "${TMP_DUMP}" ]; then
    echo "ERROR: pg_dump produced an empty backup file." >&2
    exit 1
fi

OUT_FILE=""
if [ -n "${AGE_RECIPIENT:-}" ]; then
    command -v age >/dev/null 2>&1 || { echo "ERROR: age CLI not found." >&2; exit 1; }
    OUT_FILE="${BACKUP_DIR}/${BASE_NAME}.age"
    age -r "${AGE_RECIPIENT}" -o "${OUT_FILE}" "${TMP_DUMP}"
elif [ -n "${GPG_PASSPHRASE_FILE:-}" ]; then
    command -v gpg >/dev/null 2>&1 || { echo "ERROR: gpg CLI not found." >&2; exit 1; }
    [ -r "${GPG_PASSPHRASE_FILE}" ] || { echo "ERROR: GPG_PASSPHRASE_FILE is not readable." >&2; exit 1; }
    OUT_FILE="${BACKUP_DIR}/${BASE_NAME}.gpg"
    gpg --batch --yes --symmetric --cipher-algo AES256 --passphrase-file "${GPG_PASSPHRASE_FILE}" --output "${OUT_FILE}" "${TMP_DUMP}"
elif [ "${BACKUP_REQUIRE_ENCRYPTION}" = "true" ]; then
    echo "ERROR: Encryption required (set AGE_RECIPIENT or GPG_PASSPHRASE_FILE, or explicitly disable for isolated testing)." >&2
    exit 1
else
    OUT_FILE="${BACKUP_DIR}/${BASE_NAME}"
    mv "${TMP_DUMP}" "${OUT_FILE}"
    TMP_DUMP=""
fi

OUT_DIR="$(dirname "${OUT_FILE}")"
OUT_BASE="$(basename "${OUT_FILE}")"
(cd "${OUT_DIR}" && sha256sum "${OUT_BASE}" > "${OUT_BASE}.sha256")
echo "BACKUP_OK file=${OUT_FILE}"
