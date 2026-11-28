#!/usr/bin/env bash
# Backs up the SQLite database of the training feedback deployment.
#
# Runs on the host (from a systemd timer or cron, and from ops/deploy.sh
# before the migrations). The application copies the database with SQLite’s
# backup API inside the `app` container; this script never touches the live
# database file. It checks the copy with `PRAGMA integrity_check`, packs it
# with a small manifest into a zstd-compressed tar archive, checks that the
# archive can be read, deletes old archives, and optionally copies the new
# archive off the server with rclone.
#
# Usage: ops/backup.sh --deploy-dir DIR [--backup-dir DIR] [--keep-days N]
#                      [--rclone-remote REMOTE] [--label LABEL]
#                      [--skip-if-no-database]
#
# Settings, in order of precedence: arguments, then the `.env` file of the
# deployment directory (BACKUP_DIR, BACKUP_KEEP_DAYS, BACKUP_RCLONE_REMOTE),
# then the defaults below. The deployment directory may also be given as
# FEEDBACK_DEPLOY_DIR in the environment. See ops/backup-restore.md.
#
# --skip-if-no-database: succeed without a backup when the volume holds no
# database yet (the first deployment). This is allowed only while the backup
# directory holds no archive yet: a missing database after earlier backups
# points to a wrong volume or path, and the script fails loudly instead of
# letting the application start on an empty database.
#
# When the app is not running, the one-off container uses the image of
# IMAGE_TAG from the environment, else the image of the existing app
# container, else IMAGE_TAG from `.env`, else the deployed commit
# (`git rev-parse HEAD` in the deployment directory). The image must be on
# the host; it is never pulled.
#
# With a label that starts with `pre-deploy-`, a failed off-site copy is only
# a warning, so that an rclone outage does not block deployments; the local
# archive exists either way.
#
# Exits with a nonzero status on any failure.
set -Eeuo pipefail

# --- Defaults ---
DEFAULT_BACKUP_DIR="/var/backups/feedback"
DEFAULT_KEEP_DAYS=14
ARCHIVE_PREFIX="feedback-backup-"
# The database path inside the `app` container (fixed in compose.yaml).
CONTAINER_DATABASE="/data/feedback.db"

usage() {
  sed -n '12,14p' "$0" | sed 's/^# \{0,1\}//'
}

die() {
  echo "ERROR: $*" >&2
  exit 1
}

# --- Arguments ---
deploy_dir="${FEEDBACK_DEPLOY_DIR:-}"
arg_backup_dir=""
arg_keep_days=""
arg_rclone_remote=""
label=""
skip_if_no_database="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --deploy-dir) deploy_dir="${2:?--deploy-dir needs a value}"; shift 2 ;;
    --backup-dir) arg_backup_dir="${2:?--backup-dir needs a value}"; shift 2 ;;
    --keep-days) arg_keep_days="${2:?--keep-days needs a value}"; shift 2 ;;
    --rclone-remote) arg_rclone_remote="${2:?--rclone-remote needs a value}"; shift 2 ;;
    --label) label="${2:?--label needs a value}"; shift 2 ;;
    --skip-if-no-database) skip_if_no_database="true"; shift ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; die "unknown argument: $1" ;;
  esac
done

[[ -n "$deploy_dir" ]] || die "the deployment directory is missing (--deploy-dir or FEEDBACK_DEPLOY_DIR)"
[[ -f "${deploy_dir}/compose.yaml" ]] || die "no compose.yaml in ${deploy_dir}"
ENV_FILE="${deploy_dir}/.env"
[[ -f "$ENV_FILE" ]] || die "env file not found at ${ENV_FILE}"

if [[ -n "$label" && ! "$label" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]]; then
  die "the label may contain only letters, digits, '.', '_' and '-' (at most 64 characters)"
fi

# --- Read the backup settings from .env safely (no sourcing, nothing exported) ---
# Only the BACKUP_* keys are read. Other keys stay untouched, so that, for
# example, an IMAGE_TAG exported by the deploy script keeps its value.
# Values are parsed like Docker Compose does: optional quotes, and an
# unquoted value ends before " #" (an inline comment).
env_backup_dir=""
env_keep_days=""
env_rclone_remote=""
while IFS= read -r line || [[ -n "$line" ]]; do
  # Skip blank lines and lines whose first non-space is '#'.
  [[ -z "$line" || "$line" =~ ^[[:space:]]*# ]] && continue
  # KEY=VALUE (anything after the first '=')
  if [[ "$line" =~ ^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
    key="${BASH_REMATCH[1]}"
    val="${BASH_REMATCH[2]}"
    # Trim surrounding whitespace from the value only (not inner spaces).
    val="${val#"${val%%[![:space:]]*}"}"
    val="${val%"${val##*[![:space:]]}"}"
    if [[ "$val" =~ ^\"([^\"]*)\"([[:space:]]+#.*)?$ ]]; then
      # Double-quoted, optionally followed by a comment.
      val="${BASH_REMATCH[1]}"
    elif [[ "$val" =~ ^\'([^\']*)\'([[:space:]]+#.*)?$ ]]; then
      # Single-quoted, optionally followed by a comment.
      val="${BASH_REMATCH[1]}"
    else
      # Unquoted: an inline comment starts at whitespace followed by '#'
      # (`KEY= # comment` is empty; the leading space was trimmed above).
      if [[ "$val" == \#* ]]; then val=""; fi
      val="${val%%[[:space:]]#*}"
      val="${val%"${val##*[![:space:]]}"}"
    fi
    case "$key" in
      BACKUP_DIR) env_backup_dir="$val" ;;
      BACKUP_KEEP_DAYS) env_keep_days="$val" ;;
      BACKUP_RCLONE_REMOTE) env_rclone_remote="$val" ;;
    esac
  fi
done < "$ENV_FILE"

BACKUP_DIR="${arg_backup_dir:-${env_backup_dir:-$DEFAULT_BACKUP_DIR}}"
KEEP_DAYS="${arg_keep_days:-${env_keep_days:-$DEFAULT_KEEP_DAYS}}"
RCLONE_REMOTE="${arg_rclone_remote:-$env_rclone_remote}"

[[ "$BACKUP_DIR" == /* ]] || die "the backup directory must be an absolute path: ${BACKUP_DIR}"
[[ "$KEEP_DAYS" =~ ^[0-9]+$ && "$KEEP_DAYS" -ge 1 ]] || die "the number of days to keep must be a positive integer: ${KEEP_DAYS}"

for tool in docker zstd tar sha256sum flock; do
  command -v "$tool" >/dev/null || die "${tool} is not installed"
done
if [[ -n "$RCLONE_REMOTE" ]]; then
  command -v rclone >/dev/null || die "rclone is not installed, but BACKUP_RCLONE_REMOTE is set"
fi

# --- Prep ---
umask 077
mkdir -p "$BACKUP_DIR"
DATE="$(date -u +'%Y%m%dT%H%M%SZ')"
NAME="${ARCHIVE_PREFIX}${DATE}${label:+-${label}}"
ARCHIVE="${BACKUP_DIR}/${NAME}.tar.zst"
PARTIAL="${ARCHIVE}.partial"
WORK_DIR="$(mktemp -d)"

# Remove the temporary directory and an unfinished archive on every exit,
# including failures. Installed right after mktemp, so no later `exit` or
# `set -e` abort can leak them.
trap 'rm -rf "$WORK_DIR" "$PARTIAL"' EXIT

# Prevent overlapping runs. Wait for a running backup (for example the daily
# one during a deployment) instead of failing at once.
exec 9>"${BACKUP_DIR}/.backup.lock"
flock -w 600 9 || die "another backup is still running after 10 minutes"

[[ ! -e "$ARCHIVE" ]] || die "the archive exists already: ${ARCHIVE}"

# Run from the deployment directory, so that Docker Compose also loads a
# compose.override.yaml there, as it does for the deploy script.
compose() {
  (cd "$deploy_dir" && docker compose "$@")
}

# Selects the image for one-off containers and checks that it is on this
# host, before anything is changed. Order: IMAGE_TAG from the environment,
# the image of the existing app container (running or stopped), IMAGE_TAG
# from `.env`, the deployed commit (`git rev-parse HEAD` in the deployment
# directory). Never falls back to `latest`, which is not pulled on the
# server. Exports IMAGE_TAG for all later Docker Compose commands.
select_image() {
  if [[ -z "${IMAGE_TAG:-}" ]]; then
    local container configured="" resolved
    container="$(compose ps --all --quiet app | head -n 1)"
    if [[ -n "$container" ]]; then
      configured="$(docker inspect --format '{{.Config.Image}}' "$container")"
    fi
    # Without IMAGE_TAG in the environment, Compose takes it from `.env`.
    resolved="$(compose config --images app | head -n 1)"
    if [[ "$configured" =~ :([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})$ ]]; then
      IMAGE_TAG="${BASH_REMATCH[1]}"
    elif [[ "$resolved" != *:latest ]]; then
      IMAGE_TAG="${resolved##*:}"
    else
      IMAGE_TAG="$(git -C "$deploy_dir" rev-parse --verify --quiet HEAD 2>/dev/null || true)"
    fi
    [[ -n "$IMAGE_TAG" ]] || die "cannot tell which image to use; set IMAGE_TAG=<commit sha>"
  fi
  export IMAGE_TAG
  local image
  image="$(compose config --images app | head -n 1)"
  docker image inspect "$image" >/dev/null 2>&1 \
    || die "the image ${image} is not on this host; pull it first, or choose another one with IMAGE_TAG=<commit sha>"
  echo "[*] Using the image ${image} for one-off containers."
}

# --- Run commands in the app container: the running one, or a one-off one ---
app_container="$(compose ps --status running --quiet app)"
if [[ -n "$app_container" ]]; then
  echo "[*] The app is running; using its container."
  in_app() { compose exec -T app "$@"; }
  image="$(docker inspect --format '{{.Config.Image}}' "$app_container")"
  image_id="$(docker inspect --format '{{.Image}}' "$app_container")"
else
  echo "[*] The app is not running; using a one-off container."
  in_app() { compose run --rm --no-deps -T app "$@"; }
  select_image
  image="$(compose config --images app | head -n 1)"
  image_id="$image"
fi
revision="$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image_id" 2>/dev/null || true)"

# --- Copy the database with SQLite’s backup API ---
# The copy is written to a temporary directory in the container and streamed
# to the host on stdout. The application’s own messages go to stderr.
DB_COPY="${WORK_DIR}/feedback.db"
# The single quotes are intended: the script runs in the container.
# shellcheck disable=SC2016
container_script='
set -eu
if [ ! -e "$1" ]; then
  echo "no database at $1" >&2
  exit 3
fi
dir="$(mktemp -d)"
trap '\''rm -rf "$dir"'\'' EXIT
training-feedback backup "$dir/feedback.db" --database "$1" >&2
cat "$dir/feedback.db"
'
echo "[*] Copying the database with SQLite's backup API..."
status=0
in_app sh -c "$container_script" backup "$CONTAINER_DATABASE" > "$DB_COPY" || status=$?
if [[ "$status" -eq 3 && "$skip_if_no_database" == "true" ]]; then
  # Without earlier archives this is the first deployment. With them, the
  # volume or the path is wrong, and the application must not start on a new,
  # empty database.
  earlier="$(find "$BACKUP_DIR" -maxdepth 1 -type f -name "${ARCHIVE_PREFIX}*.tar.zst" -print -quit)"
  if [[ -n "$earlier" ]]; then
    die "there is no database in the volume, but ${BACKUP_DIR} holds earlier backups (for example ${earlier}). Is the volume or the deployment directory wrong? Restore a backup with ops/restore.sh, or move the old archives away if a new, empty database is intended."
  fi
  echo "[*] There is no database yet and no earlier backup (first deployment); nothing to back up."
  exit 0
fi
[[ "$status" -eq 0 ]] || die "the database copy failed (exit status ${status})"
[[ -s "$DB_COPY" ]] || die "the database copy is empty"

# --- Check the copy ---
# The check runs on the host copy, with the sqlite3 command-line tool if it
# is installed, otherwise with Python’s sqlite3 module.
echo "[*] Running PRAGMA integrity_check on the copy..."
if command -v sqlite3 >/dev/null; then
  integrity="$(sqlite3 -readonly "$DB_COPY" 'PRAGMA integrity_check;')"
elif command -v python3 >/dev/null; then
  integrity="$(python3 -I -c '
import sqlite3, sys
connection = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
print("\n".join(row[0] for row in connection.execute("PRAGMA integrity_check")))
' "$DB_COPY")"
else
  die "neither sqlite3 nor python3 is installed for the integrity check"
fi
[[ "$integrity" == "ok" ]] || die "the integrity check failed: ${integrity}"

DB_SIZE="$(stat -c %s "$DB_COPY")"
DB_SHA256="$(sha256sum "$DB_COPY" | cut -d ' ' -f 1)"

# --- Create the manifest (no secrets) ---
MANIFEST="${WORK_DIR}/manifest.txt"
{
  echo "application: training-feedback"
  echo "timestamp_utc: ${DATE}"
  echo "label: ${label}"
  echo "host: $(hostname)"
  echo "image: ${image:-unknown}"
  echo "revision: ${revision:-unknown}"
  echo "database_file: feedback.db"
  echo "database_size_bytes: ${DB_SIZE}"
  echo "database_sha256: ${DB_SHA256}"
  echo "integrity_check: ${integrity}"
} > "$MANIFEST"

# --- Bundle and compress (zstd) ---
echo "[*] Creating the archive ${ARCHIVE}..."
tar -C "$WORK_DIR" -cf - feedback.db manifest.txt | zstd -q -T0 -19 -o "$PARTIAL"

# --- Verify the archive: read it back and compare the checksum ---
echo "[*] Verifying the archive..."
zstd -q -t "$PARTIAL"
zstd -q -dc "$PARTIAL" | tar -tf - >/dev/null
verified_sha256="$(zstd -q -dc "$PARTIAL" | tar -xOf - feedback.db | sha256sum | cut -d ' ' -f 1)"
[[ "$verified_sha256" == "$DB_SHA256" ]] || die "the database in the archive does not match the copy"
mv "$PARTIAL" "$ARCHIVE"
echo "[*] Archive size: $(stat -c %s "$ARCHIVE") bytes, database size: ${DB_SIZE} bytes"

# --- Retention (labelled archives follow the same rule) ---
echo "[*] Deleting backups older than ${KEEP_DAYS} days in ${BACKUP_DIR}..."
find "$BACKUP_DIR" -maxdepth 1 -type f -name "${ARCHIVE_PREFIX}*.tar.zst" -mtime +"$KEEP_DAYS" -print -delete

# --- Off-site copy with rclone (only when configured) ---
if [[ -n "$RCLONE_REMOTE" ]]; then
  echo "[*] Copying the archive to ${RCLONE_REMOTE}..."
  if ! rclone copy "$ARCHIVE" "$RCLONE_REMOTE"; then
    if [[ "$label" == pre-deploy-* ]]; then
      echo "WARNING: the off-site copy to ${RCLONE_REMOTE} failed; the local archive ${ARCHIVE} exists. The deployment continues." >&2
    else
      die "the off-site copy to ${RCLONE_REMOTE} failed; the local archive ${ARCHIVE} exists"
    fi
  fi
fi

echo "[*] Done: ${ARCHIVE}"
