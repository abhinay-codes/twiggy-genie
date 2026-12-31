#!/bin/sh
# Twiggy Genie — Non-Destructive PostgreSQL Restore Verification Script
#
# Restores a `.dump`, `.dump.age`, or `.dump.gpg` backup ONLY into an isolated
# database whose name strictly ends with `_restore_test`, then verifies core
# schema/version tables without printing credentials or business data.
#
# Required env vars:
#   BACKUP_FILE        Path to backup file (`.dump`, `.dump.age`, or `.dump.gpg`).
#   RESTORE_TEST_DB    Isolated target database name (MUST end with `_restore_test`).
#   Standard libpq env vars (PGHOST/PGPORT/PGUSER/PGPASSWORD or PGPASSFILE).
#
# Optional env vars:
#   PROD_DB_NAME          Extra guard ensuring RESTORE_TEST_DB != PROD_DB_NAME.
#   AGE_IDENTITY_FILE     Private `age` identity file for `.age` backups.
#   GPG_PASSPHRASE_FILE   Protected file containing GPG passphrase for `.gpg` backups.
#   CHECKPOINT_SCHEMA     Default: langgraph_checkpoints.

set -eu

: "${BACKUP_FILE:?BACKUP_FILE must be set}"
: "${RESTORE_TEST_DB:?RESTORE_TEST_DB must be set}"

CHECKPOINT_SCHEMA="${CHECKPOINT_SCHEMA:-langgraph_checkpoints}"
case "${CHECKPOINT_SCHEMA}" in
    ''|*[!a-z0-9_]*|[0-9]*)
        echo "ERROR: Invalid CHECKPOINT_SCHEMA identifier." >&2
        exit 1
        ;;
esac
TMP_DUMP=""

cleanup() {
    if [ -n "${TMP_DUMP}" ] && [ -f "${TMP_DUMP}" ]; then
        rm -f "${TMP_DUMP}"
    fi
}
trap cleanup EXIT INT TERM

case "${RESTORE_TEST_DB}" in
    *_restore_test) ;;
    *)
        echo "ERROR: Refusing to restore into '${RESTORE_TEST_DB}'; database name must end with '_restore_test'." >&2
        exit 1
        ;;
esac

if [ -n "${PROD_DB_NAME:-}" ] && [ "${RESTORE_TEST_DB}" = "${PROD_DB_NAME}" ]; then
    echo "ERROR: RESTORE_TEST_DB must not equal PROD_DB_NAME." >&2
    exit 1
fi

[ -r "${BACKUP_FILE}" ] || { echo "ERROR: BACKUP_FILE is not readable." >&2; exit 1; }

if [ -f "${BACKUP_FILE}.sha256" ]; then
    B_DIR="$(dirname "${BACKUP_FILE}")"
    B_BASE="$(basename "${BACKUP_FILE}")"
    (cd "${B_DIR}" && sha256sum -c "${B_BASE}.sha256")
fi

umask 077
case "${BACKUP_FILE}" in
    *.age)
        : "${AGE_IDENTITY_FILE:?AGE_IDENTITY_FILE is required to decrypt .age backups}"
        command -v age >/dev/null 2>&1 || { echo "ERROR: age CLI not found." >&2; exit 1; }
        TMP_DUMP="$(mktemp /tmp/twiggy_restore_XXXXXX.dump)"
        age -d -i "${AGE_IDENTITY_FILE}" -o "${TMP_DUMP}" "${BACKUP_FILE}"
        DUMP_INPUT="${TMP_DUMP}"
        ;;
    *.gpg)
        : "${GPG_PASSPHRASE_FILE:?GPG_PASSPHRASE_FILE is required to decrypt .gpg backups}"
        command -v gpg >/dev/null 2>&1 || { echo "ERROR: gpg CLI not found." >&2; exit 1; }
        TMP_DUMP="$(mktemp /tmp/twiggy_restore_XXXXXX.dump)"
        gpg --batch --yes --decrypt --passphrase-file "${GPG_PASSPHRASE_FILE}" --output "${TMP_DUMP}" "${BACKUP_FILE}"
        DUMP_INPUT="${TMP_DUMP}"
        ;;
    *.dump)
        DUMP_INPUT="${BACKUP_FILE}"
        ;;
    *)
        echo "ERROR: Unsupported backup extension (expected .dump, .dump.age, or .dump.gpg)." >&2
        exit 1
        ;;
esac

pg_restore --clean --if-exists --no-owner --no-privileges --dbname="${RESTORE_TEST_DB}" "${DUMP_INPUT}"

psql --dbname="${RESTORE_TEST_DB}" --set=ON_ERROR_STOP=1 --tuples-only --no-align \
    --command="SELECT 'alembic_version=' || version_num FROM alembic_version;" \
    --command="SELECT 'restaurants=' || COUNT(*) FROM restaurants;" \
    --command="SELECT 'orders=' || COUNT(*) FROM orders;" \
    --command="SELECT 'agent_conversations=' || COUNT(*) FROM agent_conversations;" \
    --command="SELECT 'checkpoint_migrations=' || COALESCE(MAX(v)::text, 'missing') FROM ${CHECKPOINT_SCHEMA}.checkpoint_migrations;"

echo "RESTORE_VERIFY_OK db=${RESTORE_TEST_DB}"
