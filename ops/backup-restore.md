# Backup and restore

The database is a single SQLite file, `/data/feedback.db`, in the Docker
volume `data` of the `app` service. `ops/backup.sh` backs it up every day
and before every deployment. `ops/restore.sh` puts a backup back.

Never copy `feedback.db` directly while the application runs: it uses WAL
mode, so recent changes may still be in `feedback.db-wal`. The backup script
lets the application copy the database with SQLite’s backup API
(`training-feedback backup`), which includes those changes.

## What the backup script does

1. Reads its settings from the arguments and from the `.env` file of the
   deployment directory. The file is parsed line by line, never `source`d,
   and only the `BACKUP_*` keys are read. Values follow the rules of Docker
   Compose: optional quotes, and an inline comment (` # …`) after an
   unquoted value is ignored.
2. Takes a lock (`flock` on `<backup dir>/.backup.lock`), so that two backups
   never run at the same time. A second backup waits up to 10 minutes for
   the first one, then fails.
3. Copies the database with `training-feedback backup` inside the `app`
   container: with `docker compose exec` if the app is running, otherwise in
   a one-off container (`docker compose run --rm`), for example before the
   first start. The copy is written to a temporary directory in the
   container and streamed to the host. The live database file is never
   touched. Docker Compose runs in the deployment directory, so a
   `compose.override.yaml` there applies too.

   The one-off container uses an image that is already on the host, never
   `latest` (which the server never pulls): `IMAGE_TAG` from the
   environment, else the image of the existing (stopped) app container,
   else `IMAGE_TAG` from `.env`, else the deployed commit
   (`git rev-parse HEAD` in the deployment directory). If that image is
   missing, the script fails before it starts anything.
4. Runs `PRAGMA integrity_check` on the copy on the host, with the `sqlite3`
   tool if it is installed, otherwise with Python’s `sqlite3` module.
5. Packs the copy and a `manifest.txt` (timestamp, label, host, image,
   image revision, database size and SHA-256; no secrets) into
   `feedback-backup-<UTC timestamp>[-<label>].tar.zst`.
6. Checks that the archive can be read and that the database in it has the
   same checksum as the copy. Only then is the archive renamed from
   `.partial` to its final name.
7. Deletes archives older than the configured number of days. Labelled
   archives (for example `pre-deploy-…`) follow the same rule.
8. Copies the archive with `rclone copy` to an off-site remote, if one is
   configured. If the copy fails, the script fails, except for the
   pre-deployment backups (label `pre-deploy-…`): there it only warns, so
   that an outage of the remote does not block deployments.

The script uses `umask 077`, so archives are readable by their owner only.
Temporary files are removed on every exit. Any failure gives a nonzero exit
status.

## Settings

| Argument                 | `.env` key             | Default                 |
| ------------------------ | ---------------------- | ----------------------- |
| `--deploy-dir DIR`       | (`FEEDBACK_DEPLOY_DIR` in the environment) | required |
| `--backup-dir DIR`       | `BACKUP_DIR`           | `/var/backups/feedback` |
| `--keep-days N`          | `BACKUP_KEEP_DAYS`     | `14`                    |
| `--rclone-remote REMOTE` | `BACKUP_RCLONE_REMOTE` | empty: no off-site copy |
| `--label LABEL`          |                        | none                    |
| `--skip-if-no-database`  |                        | off                     |

Arguments take precedence over `.env`. The deployment directory contains
`compose.yaml` and `.env`. A label may contain letters, digits, `.`, `_` and
`-` (at most 64 characters). With `--skip-if-no-database`, the script exits
successfully without a backup if the volume holds no database yet (the first
deployment), but only while the backup directory holds no archive
(`feedback-backup-*.tar.zst`) yet. If there are earlier archives, a missing
database means that the volume or the deployment directory is wrong, and
the script fails, so that the deployment stops instead of starting the
application on a new, empty database. Restore the newest archive then (see
below), or move the old archives away if a new database is really intended.
Without the option, a missing database is always an error.

The host needs `docker` (with the Compose plugin), `zstd`, `tar`,
`sha256sum`, `flock`, and `sqlite3` or `python3`; `rclone` only for the
off-site copy. On Debian or Ubuntu: `apt install zstd sqlite3`.

## Installation

Install both scripts into one directory (`restore.sh` calls `backup.sh` from
its own directory; `ops/deploy.sh` goes there too, see
[deployment-setup.md](deployment-setup.md)), and create the backup directory for the user that runs
the backups. That user must be in the `docker` group; the deploy user is a
good choice, because `ops/deploy.sh` runs the backup too.

```sh
sudo install -d -m 0755 /usr/local/lib/training-feedback
sudo install -m 0755 ops/backup.sh ops/restore.sh /usr/local/lib/training-feedback/
sudo install -d -m 0700 -o deploy-feedback -g deploy-feedback /var/backups/feedback
```

### Daily backup with a systemd timer

`ops/systemd/feedback-backup.service` and `ops/systemd/feedback-backup.timer`
run the backup every day at 03:15 UTC. Adjust `User`, `Group` and the paths
in the service, then:

```sh
sudo install -m 0644 ops/systemd/feedback-backup.service ops/systemd/feedback-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now feedback-backup.timer
sudo systemctl start feedback-backup.service   # one backup now, to test it
journalctl -u feedback-backup.service           # its output
systemctl list-timers feedback-backup.timer     # the next run
```

### Alternative: cron

```cron
15 3 * * * /usr/local/lib/training-feedback/backup.sh --deploy-dir /opt/feedback >>/var/log/feedback-backup.log 2>&1
```

Put this line in the crontab of the deploy user (`sudo crontab -u deploy-feedback -e`);
the log file must be writable by that user.

### Off-site copy

Configure an rclone remote for the user that runs the backups
(`rclone config`), then set `BACKUP_RCLONE_REMOTE=<remote>:<path>` in `.env`.
If the copy fails, the script exits with an error, but the local archive is
kept. Before a deployment (label `pre-deploy-…`), a failed copy is only a
warning in the deployment log, and the deployment continues. The next daily
backup copies its own archive again.

## Before every deployment

`ops/deploy.sh` runs the backup after `docker compose pull` and before the
migrations, and stops the deployment if it fails:

```sh
/usr/local/lib/training-feedback/backup.sh \
  --deploy-dir "$DEPLOY_DIR" --label "pre-deploy-${COMMIT_SHA}" --skip-if-no-database
```

These archives are named `feedback-backup-<timestamp>-pre-deploy-<commit>.tar.zst`,
so the backup taken before a given deployment is easy to find for a rollback.

## Restore

`ops/restore.sh` replaces the live database. It refuses to run without
`--yes-replace-the-database`.

```sh
sudo -u deploy-feedback /usr/local/lib/training-feedback/restore.sh \
  --deploy-dir /opt/feedback \
  --archive /var/backups/feedback/feedback-backup-20260301T031500Z.tar.zst \
  --yes-replace-the-database
```

It:

1. takes the lock of the deploy script (`<deploy dir>/.deploy.lock`), so it
   never runs during a deployment and no deployment starts during the
   restore; then selects the image (see below) and checks that it is on the
   host;
2. checks the archive: zstd integrity, the database checksum from the
   manifest, and `PRAGMA integrity_check`, and prints the manifest;
3. backs up the current database with the label `pre-restore` (skip this
   with `--no-safety-backup`, for example when the current database is
   damaged, or on a new server whose volume is still empty while the
   backup directory already holds archives);
4. stops `nginx` and `app`;
5. writes the database into the volume through a one-off `app` container,
   checks its checksum there, removes `feedback.db-wal`, `feedback.db-shm`
   and `feedback.db-journal`, and moves the new file into place;
6. runs `alembic upgrade head` of the selected image, so an older backup
   is brought to the current schema;
7. starts the stack with `docker compose up --detach --wait` and checks
   `/healthz`.

The image is `IMAGE_TAG` from the environment, else the image of the
existing app container (the release that runs now), else `IMAGE_TAG` from
`.env`, else the deployed commit (`git rev-parse HEAD` in the deployment
directory); never `latest`. To roll back to an earlier release together
with the backup taken before a later deployment, give the commit of that
release (its image must be on the host; see “Rolling back” in
[deployment-setup.md](deployment-setup.md)):

```sh
sudo -u deploy-feedback env IMAGE_TAG=<commit sha> /usr/local/lib/training-feedback/restore.sh \
  --deploy-dir /opt/feedback --archive <pre-deploy archive> --yes-replace-the-database
```

If a backup is newer than the image (its schema has migrations that the
image does not know), `alembic upgrade head` fails and the app stays
stopped. Choose a matching image and run the restore again. If a step fails
after the app was stopped, fix the cause and run the restore again, or start
the old state with `docker compose up --detach --wait` (the live database is
replaced only by the final `mv` in step 5).

### Manual restore

Without the script, the same steps are:

```sh
cd /opt/feedback
export IMAGE_TAG="$(git rev-parse HEAD)"     # the deployed image, never latest
mkdir -m 700 /tmp/restore
zstd -dc <archive> | tar -C /tmp/restore -xf -
cat /tmp/restore/manifest.txt
sha256sum /tmp/restore/feedback.db            # must match database_sha256
sqlite3 -readonly /tmp/restore/feedback.db 'PRAGMA integrity_check;'   # must print ok
docker compose stop nginx app
docker compose run --rm --no-deps -T app sh -c \
  'cat > /data/feedback.db.restoring && rm -f /data/feedback.db-wal /data/feedback.db-shm && mv /data/feedback.db.restoring /data/feedback.db' \
  < /tmp/restore/feedback.db
docker compose run --rm -T app alembic upgrade head
docker compose up --detach --wait
rm -rf /tmp/restore
```

## How the restore is tested

- `tests/test_backup_restore.py` (part of `just test`) backs up the
  database of a running application with `training-feedback backup`, checks
  the copy with `PRAGMA integrity_check`, restores it over a stale database
  with leftover `-wal`/`-shm` files, applies the migrations, and starts the
  application with it: `/healthz` answers, the administrator can sign in,
  and the event and submission are there.
- The scripts were checked by hand with Docker against a local image in a
  scratch deployment directory: backup without a database (fails, or
  succeeds with `--skip-if-no-database`), backup with the app running and
  stopped, restore without the confirmation flag (refused), restore of a
  damaged archive (refused), restore of a real archive (a later change was
  gone, `/healthz` answered), retention, the lock, and label validation.
  Repeat this check after changes to the scripts:

  ```sh
  docker build -t ghcr.io/mgerhold/feedback:localtest .
  # A scratch deployment directory with compose.yaml, ops/nginx and a .env
  # with IMAGE_TAG=localtest, NGINX_PORT=18089, BACKUP_DIR=<scratch dir>.
  # Name the scratch project on every line: without it, `down -v` would
  # remove the volume of the project of the current directory.
  docker compose -p feedback-backup-test run --rm app alembic upgrade head
  docker compose -p feedback-backup-test up -d --wait
  COMPOSE_PROJECT_NAME=feedback-backup-test ops/backup.sh --deploy-dir <dir> --label test
  COMPOSE_PROJECT_NAME=feedback-backup-test ops/restore.sh --deploy-dir <dir> \
    --archive <archive> --yes-replace-the-database
  docker compose -p feedback-backup-test down -v
  ```
