#!/usr/bin/env bash
# Deploys one commit of the training feedback application.
#
# This script is the forced command of the deploy user on the server, so it
# is the only thing that user can run over SSH:
#
#   restrict,command="/usr/local/lib/training-feedback/deploy.sh" <public-key>
#
# (`restrict` turns off port, agent and X11 forwarding, the PTY, and every
# other permission that a future OpenSSH version may add.)
#
# The GitHub workflow passes the commit to deploy as the SSH command and a
# short-lived GitHub token on stdin. The token is used to fetch the
# repository and to pull the image, and it expires when the workflow job
# ends. It never appears on a command line, and the registry login is kept
# in a temporary directory in memory (/dev/shm) that is removed on exit.
#
# The script fetches compose.yaml and ops/ of that commit into the deployment
# directory, pulls the image built from it, backs up the database, runs the
# database migrations, restarts the stack, and applies the Nginx
# configuration of the commit. The bundled nginx service is always part of
# the deployment. The database is never reset
# or seeded, and the volume is never removed.
#
# The scripts themselves (this one, backup.sh, restore.sh) are installed by
# hand and are never updated by a deployment. The script warns when the
# deployed commit contains a different version of them.
#
# See ops/deployment-setup.md for the server setup.

set -Eeuo pipefail

readonly REPOSITORY="https://github.com/mgerhold/feedback.git"
readonly IMAGE_SOURCE="https://github.com/mgerhold/feedback"
readonly REGISTRY="ghcr.io"
# Outside of any web server document root, so that the web server can never
# serve these files, for example the .env file.
readonly DEPLOY_DIR="/opt/feedback"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR

die() {
    echo "ERROR: $*" >&2
    exit 1
}

commit="${SSH_ORIGINAL_COMMAND:-}"
if [[ ! "$commit" =~ ^[0-9a-f]{40}$ ]]; then
    die "Expected a full commit SHA as the SSH command, got '$commit'."
fi

# Not exported: it is passed only to the commands that need it.
token=""
if ! IFS= read -r token || [[ -z "$token" ]]; then
    die "Expected a GitHub token on stdin."
fi

for tool in docker git flock; do
    command -v "$tool" > /dev/null || die "$tool is not installed."
done
[[ -x "$SCRIPT_DIR/backup.sh" ]] || die "$SCRIPT_DIR/backup.sh is not installed."

[[ -d "$DEPLOY_DIR" ]] || die "The deployment directory $DEPLOY_DIR does not exist."
cd "$DEPLOY_DIR"

# Created once by hand and never overwritten by a deployment.
[[ -f .env ]] || die "$DEPLOY_DIR/.env is missing. Create it first (see ops/deployment-setup.md)."

# Two deployments must never update the stack at the same time. The workflow
# already runs one deployment at a time; this also covers a manual run.
# ops/restore.sh takes the same lock.
exec 9> "$DEPLOY_DIR/.deploy.lock"
flock --nonblock 9 || die "Another deployment or a restore is running."

echo "Deploying $commit."

# The registry login lives in a temporary Docker configuration directory in
# memory and is removed on every exit. It is never written to a disk, so the
# script stops when /dev/shm cannot be used. Plugins such as `docker compose`
# are still found in the system plugin directories; a user-level plugin
# directory is linked in.
[[ -d /dev/shm && -w /dev/shm ]] \
    || die "/dev/shm is not writable; the registry login would have to be stored on disk."
docker_config="$(mktemp -d /dev/shm/feedback-deploy.XXXXXXXX)"
cleanup() {
    docker logout "$REGISTRY" > /dev/null 2>&1 || true
    rm -rf "$docker_config"
}
trap cleanup EXIT
if [[ -d "$HOME/.docker/cli-plugins" ]]; then
    ln -s "$HOME/.docker/cli-plugins" "$docker_config/cli-plugins"
fi
export DOCKER_CONFIG="$docker_config"

# Fetch compose.yaml and ops/ (the Nginx configuration) of exactly this
# commit. Git reads the token from the environment inside the helper, so it
# never shows up in a command line or in the Git configuration. Untracked
# files such as .env are left alone.
# shellcheck disable=SC2016
readonly CREDENTIAL_HELPER='!f() { echo username=x-access-token; echo "password=$GITHUB_TOKEN"; }; f'
if [[ ! -d .git ]]; then
    git init --quiet
fi
git sparse-checkout set --no-cone /compose.yaml /ops/
GITHUB_TOKEN="$token" git -c credential.helper= -c "credential.helper=$CREDENTIAL_HELPER" \
    fetch --quiet --depth 1 "$REPOSITORY" "$commit"
git checkout --quiet --force --detach FETCH_HEAD

# The installed scripts are not replaced by a deployment, so that a commit
# can never change the command that the deploy key may run. Point out when
# they differ from the deployed commit.
for script in deploy.sh backup.sh restore.sh; do
    if [[ -f "$SCRIPT_DIR/$script" ]] && ! cmp --silent "ops/$script" "$SCRIPT_DIR/$script"; then
        echo "WARNING: $SCRIPT_DIR/$script differs from ops/$script of $commit." \
            "Reinstall it by hand (see ops/deployment-setup.md)." >&2
    fi
done

printf '%s\n' "$token" \
    | docker login "$REGISTRY" --username x-access-token --password-stdin > /dev/null

# compose.yaml uses ghcr.io/mgerhold/feedback:${IMAGE_TAG}. The exported value
# takes precedence over a value in .env.
export IMAGE_TAG="$commit"

docker compose pull --quiet

# Check the Nginx configuration of this commit before anything changes, in a
# one-off container that sees the new files (and the mounts of
# compose.override.yaml). The upstream `app` is resolved at run time, so the
# check does not need a running app. An invalid configuration stops the
# deployment while the running stack keeps its old configuration.
echo "Checking the Nginx configuration."
docker compose run --rm --no-deps -T --entrypoint nginx nginx -t -q < /dev/null \
    || die "The Nginx configuration of $commit is invalid; nothing was changed."

# Before the migrations, so that a failed or unwanted migration can be undone
# with this archive. Stops the deployment if the backup fails.
"$SCRIPT_DIR/backup.sh" --deploy-dir "$DEPLOY_DIR" --label "pre-deploy-$commit" --skip-if-no-database

# -T and </dev/null: the migration must not read the SSH session's stdin.
docker compose run --rm -T app alembic upgrade head < /dev/null
docker compose up --detach --wait --remove-orphans

# Apply the Nginx configuration of this commit (checked above). `up` does
# not recreate the nginx container when only its mounted files changed, and
# nginx reads them only at start and on reload. The checkout replaces
# changed files with new ones, and the single-file mount of nginx.conf keeps
# showing the old file, so a changed nginx.conf needs a new container. The
# directories conf.d/ and snippets/ show the new files, so a reload is
# enough for them.
if docker compose exec -T nginx cat /etc/nginx/nginx.conf < /dev/null \
    | cmp --silent - ops/nginx/nginx.conf; then
    echo "Reloading nginx."
    docker compose exec -T nginx nginx -s reload < /dev/null
else
    echo "nginx.conf changed; recreating the nginx container."
    docker compose up --detach --wait --no-deps --force-recreate nginx
fi

# Removes old images of this project that no container uses any more.
docker image prune --all --force --filter "label=org.opencontainers.image.source=$IMAGE_SOURCE"

echo "Deployed $commit."
