#!/usr/bin/env bash
# Restores the SQLite database of the training feedback deployment from an
# archive created by ops/backup.sh.
#
# Usage: ops/restore.sh --deploy-dir DIR --archive FILE --yes-replace-the-database
#                       [--no-safety-backup]
#
# Steps: verify the archive (zstd, checksum from the manifest, PRAGMA
# integrity_check), back up the current database with the label
# `pre-restore` (unless --no-safety-backup), stop nginx and the app, replace
# the database in the volume and remove its -wal/-shm files, apply the
# migrations of the configured image, start the stack and check /healthz.
#
# The image is the one Docker Compose resolves (IMAGE_TAG from the
# environment or `.env`, otherwise latest). To restore together with an
# older release, run it as `IMAGE_TAG=<commit> ops/restore.sh ...`.
# See ops/backup-restore.md.
set -Eeuo pipefail

CONTAINER_DATABASE="/data/feedback.db"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  sed -n '5,6p' "$0" | sed 's/^# \{0,1\}//'
}

die() {
  echo "ERROR: $*" >&2
  exit 1
}

# --- Arguments ---
deploy_dir="${FEEDBACK_DEPLOY_DIR:-}"
archive=""
confirmed="false"
safety_backup="true"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --deploy-dir) deploy_dir="${2:?--deploy-dir needs a value}"; shift 2 ;;
    --archive) archive="${2:?--archive needs a value}"; shift 2 ;;
    --yes-replace-the-database) confirmed="true"; shift ;;
    --no-safety-backup) safety_backup="false"; shift ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; die "unknown argument: $1" ;;
  esac
done

[[ -n "$deploy_dir" ]] || die "the deployment directory is missing (--deploy-dir or FEEDBACK_DEPLOY_DIR)"
[[ -f "${deploy_dir}/compose.yaml" ]] || die "no compose.yaml in ${deploy_dir}"
[[ -f "${deploy_dir}/.env" ]] || die "env file not found at ${deploy_dir}/.env"
[[ -n "$archive" ]] || die "the archive is missing (--archive FILE)"
[[ -f "$archive" ]] || die "archive not found: ${archive}"
if [[ "$confirmed" != "true" ]]; then
  usage >&2
  die "this replaces the live database; add --yes-replace-the-database to confirm"
fi

for tool in docker zstd tar sha256sum flock; do
  command -v "$tool" >/dev/null || die "${tool} is not installed"
done

# --- Prep ---
umask 077
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "$WORK_DIR"' EXIT

# Prevent overlapping restores.
exec 9>"${deploy_dir}/.restore.lock"
flock -n 9 || die "another restore is running"

compose() {
  docker compose --project-directory "$deploy_dir" --file "${deploy_dir}/compose.yaml" "$@"
}

# --- Verify the archive ---
echo "[*] Verifying ${archive}..."
zstd -q -t "$archive"
zstd -q -dc "$archive" | tar -C "$WORK_DIR" -xf - feedback.db manifest.txt
DB_FILE="${WORK_DIR}/feedback.db"
expected_sha256="$(sed -n 's/^database_sha256: //p' "${WORK_DIR}/manifest.txt")"
actual_sha256="$(sha256sum "$DB_FILE" | cut -d ' ' -f 1)"
[[ -n "$expected_sha256" && "$expected_sha256" == "$actual_sha256" ]] \
  || die "the database in the archive does not match the checksum in its manifest"
if command -v sqlite3 >/dev/null; then
  integrity="$(sqlite3 -readonly "$DB_FILE" 'PRAGMA integrity_check;')"
elif command -v python3 >/dev/null; then
  integrity="$(python3 -I -c '
import sqlite3, sys
connection = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
print("\n".join(row[0] for row in connection.execute("PRAGMA integrity_check")))
' "$DB_FILE")"
else
  die "neither sqlite3 nor python3 is installed for the integrity check"
fi
[[ "$integrity" == "ok" ]] || die "the integrity check failed: ${integrity}"
echo "[*] Manifest:"
sed 's/^/    /' "${WORK_DIR}/manifest.txt"

# --- Safety backup of the current database ---
if [[ "$safety_backup" == "true" ]]; then
  echo "[*] Backing up the current database first..."
  "${SCRIPT_DIR}/backup.sh" --deploy-dir "$deploy_dir" --label pre-restore --skip-if-no-database
fi

# --- Replace the database in the volume ---
echo "[*] Stopping nginx and the app..."
compose stop nginx app

echo "[*] Replacing the database in the volume..."
# The single quotes are intended: the script runs in the container.
# shellcheck disable=SC2016
container_script='
set -eu
target="$1"
expected="$2"
cat > "$target.restoring"
[ "$(sha256sum "$target.restoring" | cut -d " " -f 1)" = "$expected" ] || {
  echo "the copied database does not match the archive" >&2
  rm -f "$target.restoring"
  exit 1
}
rm -f "$target-wal" "$target-shm" "$target-journal"
mv "$target.restoring" "$target"
'
compose run --rm --no-deps -T app sh -c "$container_script" restore "$CONTAINER_DATABASE" "$actual_sha256" < "$DB_FILE"

# --- Migrate and start ---
echo "[*] Applying the migrations of the configured image..."
compose run --rm --no-deps -T app alembic upgrade head

echo "[*] Starting the stack..."
compose up --detach --wait

echo "[*] Checking /healthz..."
compose exec -T app python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4).status == 200 else 1)" \
  || die "the application does not answer /healthz"

echo "[*] Done: restored ${archive}"
