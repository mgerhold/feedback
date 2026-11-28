# Deployment setup

Every push to `main` deploys the application to the production server. The
server does not give GitHub Actions an interactive shell, and it keeps no
long-lived GitHub credential.

## How deployment works

1. A push to `main` (in practice, a merged pull request) runs
   `.github/workflows/deploy.yml`. It can also be started by hand
   (**Actions → Deploy → Run workflow**), but only on `main`: every job
   checks the branch, and the GitHub environment `production`, which holds
   the deploy secrets, allows only `main`.
2. The first job checks that the deploy secrets exist. If one is missing,
   the workflow writes a notice and skips all other jobs, so that pushes stay
   green until the server is set up.
3. The `checks` job runs `just check` and `just test`. If they fail, nothing
   is built or deployed.
4. The `build` job builds the image and pushes it to GHCR with two tags: the
   full commit SHA and `latest`.
5. The `deploy` job connects over SSH. It sends the commit SHA as the
   requested SSH command and its short-lived `GITHUB_TOKEN` on stdin.
6. The deploy user’s `authorized_keys` entry ignores the requested command
   and always runs `/usr/local/lib/training-feedback/deploy.sh`.
7. The script validates the SHA, takes a lock, fetches `compose.yaml` and
   `ops/` of exactly that commit into `/opt/feedback`, logs in to GHCR with
   the token, pulls the SHA-tagged image, and checks the Nginx
   configuration of the commit (`nginx -t` in a one-off container). An
   invalid configuration fails the deployment before anything changes.
   Then it backs up the database, runs the migrations, and starts the
   stack. `docker compose up --wait` returns only after the health checks
   pass. The script then applies the Nginx configuration: it reloads nginx,
   or recreates the nginx container when `nginx.conf` itself changed. Finally
   the script removes old images of this project and logs out of GHCR.

Deployments run one at a time: a newer run waits for the running one and
never cancels it. If several pushes wait, GitHub keeps only the newest
waiting run. On the server, the deploy script and `restore.sh` take the same
lock (`/opt/feedback/.deploy.lock`), so a deployment never runs during a
restore. The deployment never deletes the database volume and never
seeds or resets the database.

### Runner minutes

The workflow is built to use few GitHub Actions minutes:

- Without the deploy secrets, only the secrets check runs (a few seconds).
  It reads the secrets of the `production` environment without creating a
  deployment there.
  This is a deliberate exception to “checks first”: when nothing can be
  deployed, the checks are skipped too. Pull requests are still checked by
  `ci.yml`. When the secrets exist, the checks always run before the build.
- Pushes that change only Markdown files (`**.md`) or
  `.github/dependabot.yml` do not start the workflow. None of these files is
  used by the running application. Start the workflow by hand to deploy such
  a commit anyway.
- `just check` and `just test` run in one job, so the setup is paid once.
- The shared setup action (`.github/actions/setup/`, also used by `ci.yml`)
  restores the Nix store (`nix-community/cache-nix-action`) and the uv cache
  from the GitHub Actions cache. The image build uses the Docker layer cache
  of GitHub Actions (`type=gha`).
- Every job has a timeout.

## Requirements

The server needs:

- Docker Engine with the Compose v2 plugin
- Git, the OpenSSH server, and `flock` (in `util-linux`)
- `zstd`, `tar`, `sha256sum`, and `sqlite3` or `python3` for the backups;
  `rclone` only for an off-site copy
- a TLS-terminating reverse proxy on the host, for example Plesk or Nginx

On Debian or Ubuntu, after installing Docker from its official repository:

```sh
apt install git util-linux zstd sqlite3
```

All commands in the server setup are run as `root` unless noted.

## Server setup

### 1. Create a restricted deploy user

```sh
useradd --system --create-home --shell /bin/bash deploy-feedback
usermod -aG docker deploy-feedback
# No password, but not locked: OpenSSH refuses key logins to a locked
# account (password `!`) on some configurations, for example with
# `UsePAM no`.
usermod -p '*' deploy-feedback
```

`useradd --system` creates the account with a locked password. `*` is not a
valid password hash either, so nobody can log in with a password, but the
account is no longer locked and SSH accepts its key.

Membership in the `docker` group is effectively root access. The account is
used only for this deployment, and its only SSH key is restricted to the
forced command configured below.

### 2. Create the deployment directory

```sh
install -d -m 700 -o deploy-feedback -g deploy-feedback /opt/feedback
```

The directory is outside of any web server document root. No initial clone
is needed: the first deployment initializes a Git repository there and
checks out `compose.yaml` and `ops/` of the deployed commit. Files that are
not in the repository, such as `.env`, `compose.override.yaml` or
`ops/nginx/conf.d/https.conf`, are never touched by a deployment. Changes
to *tracked* files, for example `ops/nginx/nginx.conf`, are reset by the
next deployment: commit such changes, or use the override mechanisms in
[nginx/README.md](nginx/README.md) (for example for the trusted proxies).

### 3. Create the `.env` file

The `.env` file is created once by hand and never overwritten by a
deployment. The deploy script refuses to run without it. Start from
`.env.example` of the repository (every setting is documented there):

```sh
curl -fsSL https://raw.githubusercontent.com/mgerhold/feedback/main/.env.example \
  -o /opt/feedback/.env
chown deploy-feedback:deploy-feedback /opt/feedback/.env
chmod 600 /opt/feedback/.env
```

If the repository is private, copy the file from a checkout instead. Then
generate a session secret:

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
```

and set at least these values in `/opt/feedback/.env`:

```dotenv
PUBLIC_BASE_URL=https://feedback.example.com
SESSION_SECRET=<the generated secret>
# The host reverse proxy and the bundled Nginx both append to
# X-Forwarded-For. Empty also means 2 (compose.yaml).
TRUSTED_PROXY_COUNT=2
# A free port on the loopback interface for the host reverse proxy.
NGINX_BIND_ADDRESS=127.0.0.1
NGINX_PORT=8082
# Set by the deploy script; leave it empty.
IMAGE_TAG=
```

Check that the port is free (`ss -ltn`). Other applications on the same
server may already use 8080 or 8081. Also set `DISPLAY_TIMEZONE`,
`DEFAULT_LANGUAGE`, and the SMTP settings if needed. `DATABASE_PATH` is
ignored: `compose.yaml` always uses the path on the volume.

#### Optional: your own privacy information

`PRIVACY_TEXT_FILE_EN` and `PRIVACY_TEXT_FILE_DE` are paths **inside the
app container**. Put the files on the server and mount them into the
container with a `compose.override.yaml` in `/opt/feedback` (Docker Compose
loads it automatically, also in the deploy and backup scripts, and a
deployment never overwrites it):

```sh
install -d -m 755 /etc/feedback
# Write /etc/feedback/privacy-en.txt and /etc/feedback/privacy-de.txt
# (plain UTF-8 text, blank lines between paragraphs), readable by everyone:
chmod 644 /etc/feedback/privacy-*.txt
cat > /opt/feedback/compose.override.yaml <<'EOF'
services:
  app:
    volumes:
      - /etc/feedback/privacy-en.txt:/config/privacy-en.txt:ro
      - /etc/feedback/privacy-de.txt:/config/privacy-de.txt:ro
EOF
chown deploy-feedback:deploy-feedback /opt/feedback/compose.override.yaml
```

and in `/opt/feedback/.env`:

```dotenv
PRIVACY_TEXT_FILE_EN=/config/privacy-en.txt
PRIVACY_TEXT_FILE_DE=/config/privacy-de.txt
```

The application runs as a non-root user, so the files must be readable by
everyone. It reads them at startup and refuses to start if one is missing.
After a change, restart the app (`docker compose up --detach --wait
--force-recreate app` with `IMAGE_TAG` set as shown under “Create the first
administrator”).

### 4. Install the scripts

From a checkout of this repository on the server (or after copying the
three files there):

```sh
install -d -m 755 /usr/local/lib/training-feedback
install -o root -g root -m 755 ops/deploy.sh ops/backup.sh ops/restore.sh \
  /usr/local/lib/training-feedback/
install -d -m 700 -o deploy-feedback -g deploy-feedback /var/backups/feedback
```

The installed copies are owned by root, so the deploy user cannot change
the command it is allowed to run. A deployment never updates them: a commit
in the repository must not be able to change what the deploy key can do.
When the deployed commit contains a different version of one of them, the
deploy script prints a warning in the workflow log. Then review the change
and install the scripts again with the command above (from
`/opt/feedback/ops/`, which holds the deployed version).

`deploy.sh` calls `backup.sh` from its own directory, and `restore.sh` does
the same, so keep the three scripts together. See
[backup-restore.md](backup-restore.md) for the backup settings in `.env`
(`BACKUP_DIR`, `BACKUP_KEEP_DAYS`, `BACKUP_RCLONE_REMOTE`).

### 5. Create and restrict an SSH key

Generate a dedicated key pair on a trusted local machine, not on the server:

```sh
ssh-keygen -t ed25519 -N "" -C "github-actions-deploy-feedback" -f deploy-feedback
```

Install its public key on the server. Replace `<public-key>` with the
complete single line from `deploy-feedback.pub`:

```sh
home=/home/deploy-feedback
install -d -m 700 -o deploy-feedback -g deploy-feedback "$home/.ssh"

echo 'restrict,command="/usr/local/lib/training-feedback/deploy.sh" <public-key>' \
  > "$home/.ssh/authorized_keys"
chown deploy-feedback:deploy-feedback "$home/.ssh/authorized_keys"
chmod 600 "$home/.ssh/authorized_keys"
```

The forced command prevents this key from opening a shell or running another
program. `restrict` turns off port, agent and X11 forwarding, the PTY, and
any other permission that a future OpenSSH version adds. (Very old OpenSSH
versions before 7.2 do not know `restrict`; there, use
`command="…",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty`
instead.) A test connection without a commit must fail with
`Expected a full commit SHA`. That confirms that the restriction works:

```sh
ssh -i deploy-feedback deploy-feedback@<server-hostname>
```

If the SSH server allows only some users (`AllowUsers` or `AllowGroups` in
`/etc/ssh/sshd_config`), add `deploy-feedback`.

### 6. Record the server host key

Create the known-hosts value on a trusted machine:

```sh
ssh-keyscan -t ed25519 <server-hostname> > deploy-known-hosts
ssh-keygen -lf deploy-known-hosts
```

If the SSH server listens on another port than 22, add `-p <port>` to
`ssh-keyscan`; the line then starts with `[<server-hostname>]:<port>`, which
is what `ssh` looks up for that port.

Before trusting it, compare that fingerprint with the real host key
fingerprint, read directly on the server:

```sh
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

The fingerprints must match. The workflow uses strict host key checking, so
a man-in-the-middle server can never receive the deployment token. The
workflow connects to port 22, or to the port in the optional secret
`DEPLOY_PORT`.

### 7. Create the `production` environment and its secrets

The deploy secrets are secrets of the GitHub environment `production`, not
repository secrets, so that only the deployment of `main` can read them.

1. **Repository settings → Environments → New environment**, name
   `production`. (If a workflow run created it already, open it.)
2. Under **Deployment branches and tags**, choose **Selected branches and
   tags** and add the branch rule `main`. Runs on other branches then
   cannot use the environment or its secrets. Do not add required
   reviewers or a wait timer: every push to `main` deploys automatically.
3. Under **Environment secrets**, add:

| Secret | Value |
| --- | --- |
| `DEPLOY_HOST` | Server host name or IP address, without `https://` |
| `DEPLOY_USER` | `deploy-feedback` |
| `DEPLOY_SSH_KEY` | Complete private key from step 5 (`deploy-feedback`) |
| `DEPLOY_KNOWN_HOSTS` | Verified known-hosts line from step 6 |
| `DEPLOY_PORT` | Optional: the SSH port, if it is not 22 |

If these secrets exist as repository secrets from an earlier setup, delete
them there. Then delete the private key from the local machine. The workflow supplies
`GITHUB_TOKEN` automatically, with `contents: read` and `packages: read`
for the deploy job. No GitHub token or registry password is stored on the
server, and the image may stay private.

The workflow deploys as soon as the four required secrets exist. Set them
last, after the other steps.

### 8. Configure the host reverse proxy

The bundled Nginx listens on `127.0.0.1:${NGINX_PORT}` (8082 in the example
above). The host reverse proxy ends TLS for the public host name and
forwards plain HTTP to it. It must set `X-Forwarded-For` and
`X-Forwarded-Proto`. See [nginx/README.md](nginx/README.md) for details.

With an Nginx on the host:

```nginx
location / {
    proxy_pass http://127.0.0.1:8082;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    client_max_body_size 1m;
    # No access log here: it would store client addresses and the public
    # links /e/<slug>/<token>. The bundled Nginx already logs every request
    # without them.
    access_log off;
}
```

With Plesk: create the domain, get a Let’s Encrypt certificate for it, and
turn on **Permanent SEO-safe 301 redirect from HTTP to HTTPS**. Then put the
`location` block above into **Apache & nginx Settings → Additional nginx
directives**, written as `location ~ ^/ { … }`, because Plesk defines
`location /` itself.

**HSTS:** the application sends `Strict-Transport-Security` itself when
`PUBLIC_BASE_URL` starts with `https://`. Do not add the header in the host
proxy as well (in Plesk, leave HSTS off in **SSL/TLS Certificates** or the
SSL It! extension), because browsers then receive two of them.

#### The access log of the host proxy

The host proxy sees every request before the bundled Nginx, so its access
log would store what the application deliberately never logs: the client
address, the user agent, and the full path, which contains the token of the
public feedback link (`/e/<slug>/<token>`). Turn it off, or log anonymized
lines only.

- **Nginx on the host:** `access_log off;` in the `location` (as above) or
  in the `server` block of this host name. To keep a log, define a format
  without `$remote_addr`, `$http_user_agent`, `$http_referer` and
  `$request_uri`/`$request`, and with the token replaced, at the `http`
  level, for example in `/etc/nginx/conf.d/feedback-log-format.conf`, and
  use it in the `server` block:

  ```nginx
  map $uri $feedback_redacted_path {
      "~^(?<prefix>/e/[^/]+/)[^/]+(?<rest>.*)$" "${prefix}<token>${rest}";
      default $uri;
  }
  log_format feedback_privacy '[$time_iso8601] "$request_method $feedback_redacted_path" '
                              '$status $body_bytes_sent $request_time';
  ```

  ```nginx
  access_log /var/log/nginx/feedback.access.log feedback_privacy;
  ```

- **Plesk:** Plesk writes the access log of a domain from its own `server`
  block (`/var/www/vhosts/system/<domain>/logs/proxy_access_ssl_log`).
  `access_log off;` inside the `location ~ ^/ { … }` block above turns it off
  for all requests to the application, because they are all handled by that
  location. Apache does not see these requests, so it logs nothing. Then
  delete the old log files, and under **Logs → Log Rotation** (or **Log
  Settings**) rotate daily and keep few files, because the error log can
  still contain a client address and a request line. The web statistics of
  the domain (AWStats, Webalizer) then stay empty, which is intended.

Error logs of the host proxy can still contain the client address and the
request line, including a token, for example when the application is down.
Keep the error log level at `error` or higher and rotate the logs quickly.

Keep the Nginx port on the loopback interface. `TRUSTED_PROXY_COUNT=2`
matches this setup: the host proxy and the bundled Nginx both append to
`X-Forwarded-For`.

### 9. Install the daily backup

`ops/systemd/feedback-backup.service` and `feedback-backup.timer` run
`backup.sh` every day at 03:15 UTC as `deploy-feedback`. Install them from
the checkout:

```sh
install -m 644 ops/systemd/feedback-backup.service ops/systemd/feedback-backup.timer \
  /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now feedback-backup.timer
systemctl list-timers feedback-backup.timer
```

Test the service after the first deployment (before it, there is no
database to back up):

```sh
systemctl start feedback-backup.service
journalctl -u feedback-backup.service
ls -l /var/backups/feedback
```

[backup-restore.md](backup-restore.md) describes the backup, the off-site
copy with rclone, and the restore.

## First deployment and checks

After all steps, start **Actions → Deploy → Run workflow** on `main` (or
merge a pull request). The deploy job log shows the output of the deploy
script. Then check on the server:

```sh
cd /opt/feedback
sudo -u deploy-feedback docker compose ps
curl --fail http://127.0.0.1:8082/healthz
curl --fail https://feedback.example.com/healthz
```

Both services should be `healthy`. A failed fetch, pull, backup, migration,
start, health check, or Nginx configuration check fails the deploy job.

Docker keeps the logs of both containers (`docker compose logs`) in at most
three files of 10 MB each per container (`logging` in `compose.yaml`), so
they never grow without limit.

If the first deployment finds no database but `/var/backups/feedback`
already holds archives (for example after moving to a new server, or with a
wrong deployment directory), the pre-deployment backup fails on purpose and
nothing starts on an empty database. Restore the newest archive with
`restore.sh --no-safety-backup` (see [backup-restore.md](backup-restore.md))
and run the deployment again, or move the old archives away if a new, empty
database is really intended.

### Create the first administrator

There are no default credentials. Create the first administrator with the
command-line interface in a one-off container. It asks for the password
twice:

```sh
sudo -u deploy-feedback -s
cd /opt/feedback
export IMAGE_TAG="$(git rev-parse HEAD)"   # the deployed image
docker compose run --rm app training-feedback create-admin <username> --language de
exit
```

`IMAGE_TAG` selects the image of the deployed commit, which is on the server.
Without it, Docker Compose would use `latest`, which is not pulled. Use the
same pattern for `training-feedback reset-password <username>` and other
manual commands. Then sign in at `https://feedback.example.com/admin`.

## Rolling back

`main` always deploys its newest commit, so the lasting fix is a new commit
on `main`, for example `git revert` of the bad change in a pull request.

**First, pause the deployments**, so that no push to `main` deploys the bad
commit again (and, after a migration, migrates the restored database again)
while you roll back: **Actions → Deploy → ⋯ → Disable workflow**, or
`gh workflow disable deploy.yml`. A run that is already waiting still
starts; cancel it on its run page.

Then go back quickly:

**Pick a commit that was actually deployed.** Only commits that a
successful Deploy run built have an image. Pushes that changed only
documentation, skipped runs and pushes before the deploy secrets existed
have none. Take the SHA from a successful run under **Actions → Deploy**, or
from the name of a `pre-deploy-<sha>` archive in the backup directory (that
SHA was being deployed when the archive was taken; check that its run
succeeded).

**Without a new migration** (the bad commit did not change the database
schema), deploy an earlier commit again by running the deploy script by
hand on the server. (Re-running the old Deploy workflow run would also
work, but only while the workflow is enabled, when a new push could deploy
in between.) The script needs a GitHub token that can read the repository
and the package, for example a classic personal access token with
`read:packages` (and `repo` if the repository is private) and a short
expiry. The token is read without echo and given on stdin:

```sh
read -rs token
printf '%s\n' "$token" \
  | sudo -u deploy-feedback env SSH_ORIGINAL_COMMAND=<commit sha> \
      /usr/local/lib/training-feedback/deploy.sh
unset token
```

**After a migration** (the bad deployment already ran a new migration), the
older image cannot use the newer schema, and its `alembic upgrade head`
fails. Restore the backup taken right before the bad deployment, together
with the image of the earlier commit. Changes made after that deployment
(new feedback, edits) are lost; `restore.sh` first saves them in a
`pre-restore` backup.

1. Find the archive. Its name contains the SHA of the bad deployment:

   ```sh
   ls /var/backups/feedback/*-pre-deploy-<bad commit sha>.tar.zst
   ```

2. Make sure the image of the earlier commit is on the server. The deploy
   script removed old images, so pull it again (log in first if the package
   is private, with a token as above):

   ```sh
   sudo -u deploy-feedback -s
   # Keep the login in memory, not in ~/.docker/config.json.
   export DOCKER_CONFIG="$(mktemp -d /dev/shm/rollback.XXXXXXXX)"
   read -rs token
   printf '%s\n' "$token" | docker login ghcr.io --username <github user> --password-stdin
   unset token
   docker pull ghcr.io/mgerhold/feedback:<earlier commit sha>
   docker logout ghcr.io
   rm -rf "$DOCKER_CONFIG"
   exit
   ```

3. Restore the archive with that image. `IMAGE_TAG` is required here:
   without it, `restore.sh` uses the image of the running app container,
   which is the bad release.

   ```sh
   sudo -u deploy-feedback env IMAGE_TAG=<earlier commit sha> \
     /usr/local/lib/training-feedback/restore.sh \
     --deploy-dir /opt/feedback \
     --archive /var/backups/feedback/<archive> \
     --yes-replace-the-database
   ```

4. Revert the bad commit on `main` (a pull request with `git revert`). The
   revert has the earlier schema. While the workflow is disabled, merging it
   deploys nothing. Never re-run a deployment of the bad commit: it would
   migrate the database again.

**Last, resume the deployments** once the revert (or another fix) is on
`main`: **Actions → Deploy → Enable workflow**, or
`gh workflow enable deploy.yml`. Enabling does not start a run, so start
**Actions → Deploy → Run workflow** on `main`. It deploys the newest commit
of `main`, which then finds the database at its schema.

## Changing the setup

- **New settings:** edit `/opt/feedback/.env`, then start the workflow again
  (or run `docker compose up --detach --wait` with `IMAGE_TAG` set as above).
- **Nginx configuration:** a deployment applies the files in `ops/nginx/` of
  the deployed commit (check, then reload or recreate). After a manual
  change on the server, run `docker compose exec nginx nginx -t` and
  `docker compose exec nginx nginx -s reload`. Nginx finds a recreated app
  container by itself (it looks up `app` again every 10 seconds); if it
  still answers 502 after a manual `docker compose up`, reload it the same
  way.
- **New deploy key:** repeat steps 5 and 7.
- **New server host key:** repeat steps 6 and 7.
- **Pause deploying:** disable the Deploy workflow (see “Rolling back”).
- **Stop deploying for good:** delete one of the deploy secrets of the
  `production` environment. Pushes to `main` then stay green and deploy
  nothing.
