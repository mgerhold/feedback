# Nginx configuration

The `nginx` service in `compose.yaml` mounts these files:

- `nginx.conf`: global settings: timeouts, body size limit, trusted
  forwarded headers, the privacy-conscious access log, rate limit zones,
  and gzip.
- `conf.d/feedback.conf`: the site: reverse proxy to `app:8080`, rate
  limits per route, and security headers.
- `snippets/proxy.conf`: proxy headers, proxy timeouts, and security headers
  shared by all server blocks.
- `snippets/https.conf.example`: an optional HTTPS server block. It is not
  active, because only `conf.d/*.conf` is loaded.

## What the configuration does

- **Client address.** `X-Forwarded-For` is trusted only from private
  networks (the host proxy reaches the container through the Docker
  gateway). Nginx passes the header on and appends its own peer, so set
  `TRUSTED_PROXY_COUNT` to the number of proxies in front of the app: 2 with
  a host proxy plus this Nginx (the default in `compose.yaml`), 1 with this
  Nginx alone.
- **Access log.** Time, method, path, status, size, and duration only. No
  client address, user agent, referrer, or query string. Public tokens are
  replaced: `/e/my-training/<token>`. Uvicorn’s own access log is turned off.
- **Rate limits** per client address: generous for `/e/` (10 requests per
  second, bursts of 100), because a whole classroom often shares one NAT
  address; strict for `/admin/login` (10 per minute, bursts of 10); 20 per
  second for everything else. Excess requests get status 429.
- **Body size.** `client_max_body_size 1m` matches the default
  `MAX_REQUEST_BODY_BYTES`. Change both together.
- **Security headers.** `X-Content-Type-Options`, `Referrer-Policy`,
  `X-Frame-Options`, `Cross-Origin-Opener-Policy`, `Permissions-Policy`, and
  `X-Robots-Tag` (for `/e/` and `/admin`) are added only when the app does not
  send them, so they never conflict with the app’s own headers. The Content
  Security Policy comes from the app.
- **Static files** (`/static/`) are compressed with gzip and cached for one
  day, unless the app sets its own `Cache-Control`.

## HTTPS

Nginx never obtains certificates by itself. Choose one option.

### Option 1: TLS at the host reverse proxy (default)

The host reverse proxy (for example Plesk, Caddy, or an Nginx on the host)
ends TLS for `feedback.example.com` and forwards plain HTTP to
`http://127.0.0.1:${NGINX_PORT}` (default 8080). It must set
`X-Forwarded-For` and `X-Forwarded-Proto`. Set in `.env`:

```dotenv
PUBLIC_BASE_URL=https://feedback.example.com
TRUSTED_PROXY_COUNT=2
```

The host proxy manages the certificates, for example with Let’s Encrypt.
Let it also send `Strict-Transport-Security`.

### Option 2: TLS in the bundled Nginx

Use this when nothing else runs on ports 80 and 443 of the server.

1. Get a certificate on the host, for example with certbot in webroot mode:

   ```sh
   sudo mkdir -p /var/www/certbot
   sudo certbot certonly --webroot -w /var/www/certbot -d feedback.example.com
   ```

   For the very first certificate, nothing serves the webroot yet. Run
   `sudo certbot certonly --standalone -d feedback.example.com` once while
   the stack is stopped. Later renewals use the webroot, which the bundled
   Nginx serves. Then change the renewal to webroot mode with
   `sudo certbot certonly --webroot -w /var/www/certbot -d feedback.example.com --force-renewal`
   after step 4.

2. Copy `snippets/https.conf.example` to `conf.d/https.conf` and replace
   `feedback.example.com` with your host name.

3. Create `compose.override.yaml` next to `compose.yaml` (Docker Compose
   loads it automatically, and deployments do not overwrite it):

   ```yaml
   services:
     nginx:
       ports: !override
         - "80:80"
         - "443:443"
       volumes:
         - /etc/letsencrypt:/etc/letsencrypt:ro
         - /var/www/certbot:/var/www/certbot:ro
   ```

4. Set `PUBLIC_BASE_URL=https://feedback.example.com` and
   `TRUSTED_PROXY_COUNT=1` in `.env`, then run
   `docker compose up --detach --wait`.

5. Reload Nginx after each renewal with a certbot deploy hook, for example
   `/etc/letsencrypt/renewal-hooks/deploy/reload-feedback-nginx.sh`:

   ```sh
   #!/bin/sh
   cd /opt/feedback && docker compose exec -T nginx nginx -s reload
   ```

No extra Compose service is needed: certbot runs on the host (its systemd
timer renews the certificates).

Note: `conf.d/https.conf` is not part of the repository. If the deploy script
replaces `ops/nginx/` with the files of a commit, keep the file outside of it
and mount it in `compose.override.yaml` instead, for example
`- /etc/feedback/https.conf:/etc/nginx/conf.d/https.conf:ro`.

## Without the bundled Nginx

The app also runs behind an existing reverse proxy alone. Start only the
`app` service and publish its port on the loopback interface, for example
with this `compose.override.yaml`:

```yaml
services:
  app:
    ports: ["127.0.0.1:8000:8080"]
```

Then run `docker compose up --detach --wait app`. Set
`TRUSTED_PROXY_COUNT=1` in `.env` (only your proxy appends to
`X-Forwarded-For`). Your proxy should:

- end TLS and forward to `http://127.0.0.1:8000`,
- set `X-Forwarded-For` (append, do not pass on a client value unchanged)
  and `X-Forwarded-Proto`,
- limit the request body to at least `MAX_REQUEST_BODY_BYTES`,
- not log client addresses, user agents, query strings, or the token in
  `/e/<slug>/<token>` paths,
- rate limit `/admin/login` strictly and `/e/` generously.

Residual case: Nginx logs upstream errors (for example when the app is down)
at level `error`, and these messages can still contain the client address and
the request line, including a public token. Keep Nginx logs short-lived.

The app has its own login rate limit and body size limit, so these are
defense in depth.
