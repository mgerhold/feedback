#!/usr/bin/env python3
"""Smoke test of the real Docker stack (app + bundled Nginx), walked over HTTP like a browser would.

It builds the image, migrates a fresh database, starts the stack in its own Compose project
(`training-feedback-smoke`, port 18080 by default, `SMOKE_PORT` or `--port` to change it) with a generated
environment file, and always removes the project and its volume at the end. The user's own stack (project
`training-feedback`, `.env`) is never touched or read. Standard library only.
"""

import argparse
import csv
import http.cookiejar
import io
import json
import re
import secrets
import socket
import subprocess  # noqa: S404 (used only to run fixed docker compose commands)
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import Final
from typing import Optional

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
PROJECT: Final = "training-feedback-smoke"
ADMIN_NAME: Final = "smoke-admin"
IMAGE: Final = "training-feedback-smoke:dev"


class SmokeFailure(Exception):
    """A step failed; the message says why."""


class Reply:
    def __init__(self, status: int, headers: dict[str, str], body: str) -> None:
        self.status: Final = status
        self.headers: Final = headers
        self.body: Final = body

    def location(self) -> str:
        return self.headers.get("location", "")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> Optional[urllib.request.Request]:
        return None


class Browser:
    """An HTTP client with its own cookie jar that never follows redirects. Requests go through Nginx."""

    def __init__(self, base_url: str) -> None:
        self.base_url: Final = base_url
        self._jar: Final = http.cookiejar.CookieJar()
        self._opener: Final = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPCookieProcessor(self._jar))

    def get(self, path: str) -> Reply:
        return self._send(urllib.request.Request(self.base_url + path))  # noqa: S310 (http URL built from our port)

    def post(self, path: str, fields: list[tuple[str, str]], headers: dict[str, str] | None = None) -> Reply:
        """Post a form like a browser: by default with the `Origin` header of the page."""
        request: Final = urllib.request.Request(  # noqa: S310
            self.base_url + path,
            data=urllib.parse.urlencode(fields).encode(),
            headers={
                "Origin": self.base_url,
                "Content-Type": "application/x-www-form-urlencoded",
                **(headers or {}),
            },
            method="POST",
        )
        return self._send(request)

    def _send(self, request: urllib.request.Request) -> Reply:
        try:
            with self._opener.open(request, timeout=20) as response:  # noqa: S310
                return Reply(response.status, _lower_headers(response.headers.items()), response.read().decode())
        except urllib.error.HTTPError as error:
            with error:
                return Reply(error.code, _lower_headers(error.headers.items()), error.read().decode())

    def cookie_names(self) -> set[str]:
        return {cookie.name for cookie in self._jar}


def _lower_headers(items: list[tuple[str, str]]) -> dict[str, str]:
    return {name.lower(): value for name, value in items}


class _FormParser(HTMLParser):
    """Collects the fields of the first form whose action matches, like a browser would submit them."""

    def __init__(self) -> None:
        super().__init__()
        self.values: dict[str, str] = {}
        self.first_radio: dict[str, str] = {}
        self.options: list[str] = []
        self.texts: list[str] = []
        self._in_select = False
        self._textarea: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        a: Final = {name: value or "" for name, value in attrs}
        name: Final = a.get("name", "")
        if tag == "input" and name:
            kind: Final = a.get("type", "text")
            if kind == "hidden":
                self.values[name] = a.get("value", "")
            elif kind in {"radio", "checkbox"}:
                _ = self.first_radio.setdefault(name, a.get("value", ""))
            elif kind in {"text", "number"}:
                self.texts.append(name)
        elif tag == "textarea" and name:
            self.texts.append(name)
        elif tag == "select":
            self._in_select = True
        elif tag == "option" and self._in_select:
            self.options.append(a.get("value", ""))

    def handle_endtag(self, tag: str) -> None:
        if tag == "select":
            self._in_select = False


def _parse(html: str) -> _FormParser:
    parser: Final = _FormParser()
    parser.feed(html)
    return parser


def _csrf(html: str) -> str:
    match: Final = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if match is None:
        raise SmokeFailure("no csrf_token field in the page")
    return match.group(1)


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)


def _expect_status(reply: Reply, status: int, what: str) -> None:
    _expect(reply.status == status, f"{what}: expected HTTP {status}, got {reply.status} {reply.location()}".strip())


class Stack:
    """The Compose project of the smoke test. Every command carries the project name."""

    def __init__(self, port: int, workdir: Path) -> None:
        self.port: Final = port
        self.env_file: Final = workdir / "smoke.env"
        self.override: Final = workdir / "compose.smoke.yaml"
        self.base_url: Final = f"http://localhost:{port}"
        self.admin_password: Final = secrets.token_urlsafe(18)
        env_lines: Final = [
            f"SESSION_SECRET={secrets.token_urlsafe(48)}",
            f"PUBLIC_BASE_URL={self.base_url}",
            "TRUSTED_PROXY_COUNT=1",
            "NGINX_BIND_ADDRESS=127.0.0.1",
            f"NGINX_PORT={port}",
        ]
        _ = self.env_file.write_text("\n".join(env_lines) + "\n")
        # `compose.yaml` reads `.env` for the app; replace it with the generated file, and do not reuse the image tag
        # of the development stack.
        _ = self.override.write_text(
            f"services:\n  app:\n    image: {IMAGE}\n    env_file: !override\n      - {self.env_file}\n"
        )

    def compose(
        self, *args: str, stdin: Optional[str] = None, capture: bool = False, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        command: Final = [
            "docker", "compose", "-p", PROJECT, "--project-directory", str(REPO_ROOT),
            "--env-file", str(self.env_file),
            "-f", str(REPO_ROOT / "compose.yaml"), "-f", str(REPO_ROOT / "compose.dev.yaml"), "-f", str(self.override),
            *args,
        ]  # fmt: skip
        return subprocess.run(  # noqa: S603 (fixed docker compose command)
            command, input=stdin, text=True, capture_output=capture, check=check, cwd=REPO_ROOT
        )

    def logs(self, *services: str) -> str:
        return self.compose("logs", "--no-color", *services, capture=True, check=False).stdout

    def teardown(self) -> None:
        _ = self.compose("down", "-v", "--remove-orphans", check=False, capture=True)


def _wait_for_nginx(browser: Browser) -> None:
    deadline: Final = time.monotonic() + 30
    while True:
        try:
            if browser.get("/healthz").status == 200:
                return
        except (urllib.error.URLError, OSError):
            pass
        if time.monotonic() > deadline:
            raise SmokeFailure("the stack does not answer on /healthz")
        time.sleep(1)


Step = Callable[[], None]


class Walk:
    """The steps of the main flow. State passes from one step to the next through attributes."""

    def __init__(self, stack: Stack) -> None:
        self.stack: Final = stack
        self.admin: Final = Browser(stack.base_url)
        self.visitor: Final = Browser(stack.base_url)
        self.event_id = 0
        self.public_path = ""
        self.submission_id = ""
        self.access_token = ""

    def home_page(self) -> None:
        reply: Final = self.visitor.get("/")
        _expect_status(reply, 200, "GET /")
        _expect('href="/admin/login"' in reply.body, "the home page has no sign-in link")

    def switch_language(self) -> None:
        # Chromium sends `Origin: null` here because the app sends `Referrer-Policy: no-referrer`.
        chromium: Final = {"Origin": "null", "Sec-Fetch-Site": "same-origin"}
        reply: Final = self.visitor.post("/language/de", [("next", "/")], chromium)
        _expect_status(reply, 303, "POST /language/de")
        _expect("language" in self.visitor.cookie_names(), "no language cookie was set")
        _expect('lang="de"' in self.visitor.get("/").body, "the home page is not German after the switch")
        _expect_status(self.visitor.post("/language/en", [("next", "/")], chromium), 303, "POST /language/en")
        _expect('lang="en"' in self.visitor.get("/").body, "the home page is not English after switching back")

    def login(self) -> None:
        page: Final = self.admin.get("/admin/login")
        _expect_status(page, 200, "GET /admin/login")
        reply: Final = self.admin.post(
            "/admin/login",
            [
                ("csrf_token", _csrf(page.body)),
                ("next", "/admin"),
                ("username", ADMIN_NAME),
                ("password", self.stack.admin_password),
            ],
        )
        _expect_status(reply, 303, "POST /admin/login")
        _expect(reply.location().rstrip("/").endswith("/admin"), f"login redirects to {reply.location()!r}")
        _expect_status(self.admin.get("/admin"), 200, "GET /admin")

    def create_event(self) -> None:
        page: Final = self.admin.get("/admin/events/new")
        _expect_status(page, 200, "GET /admin/events/new")
        form: Final = _parse(page.body)
        templates: Final = [value for value in form.options if value.isdigit()]
        _expect(bool(templates), "no built-in questionnaire template to choose")
        reply: Final = self.admin.post(
            "/admin/events/new",
            [
                ("csrf_token", _csrf(page.body)),
                ("template", templates[0]),
                ("title", "Smoke test training"),
                ("description", "Created by the smoke test"),
                ("customer_name", "Smoke GmbH"),
                ("expected_participants", "5"),
            ],
        )
        _expect_status(reply, 303, "POST /admin/events/new")
        match: Final = re.search(r"/admin/events/(\d+)$", urllib.parse.urlsplit(reply.location()).path)
        _expect(match is not None, f"unexpected redirect after creating the event: {reply.location()!r}")
        assert match is not None  # noqa: S101 (narrowing for the type checker)
        self.event_id = int(match.group(1))

    def publish_event(self) -> None:
        path: Final = f"/admin/events/{self.event_id}"
        confirmation: Final = self.admin.get(f"{path}/publish")
        _expect_status(confirmation, 200, "GET publish confirmation")
        reply: Final = self.admin.post(f"{path}/publish", [("csrf_token", _csrf(confirmation.body))])
        _expect_status(reply, 303, "POST publish")
        detail: Final = self.admin.get(path)
        _expect_status(detail, 200, "GET event detail")
        match: Final = re.search(r'id="public-url"[^>]*value="([^"]+)"', detail.body)
        _expect(match is not None, "the detail page shows no public URL")
        assert match is not None  # noqa: S101
        url: Final = urllib.parse.urlsplit(match.group(1).replace("&amp;", "&"))
        _expect(re.fullmatch(r"/e/[^/]+/[^/]+", url.path) is not None, f"unexpected public path {url.path!r}")
        self.public_path = url.path
        self.access_token = url.path.rsplit("/", 1)[1]

    def _form_fields(self, page: Reply) -> list[tuple[str, str]]:
        form: Final = _parse(page.body)
        fields: Final = [("csrf_token", _csrf(page.body)), *form.values.items()]
        _expect("client_submission_id" in form.values, "the form has no client_submission_id")
        self.submission_id = form.values["client_submission_id"]
        fields.extend((name, value) for name, value in form.first_radio.items())
        fields.extend((name, "Fine") for name in form.texts)
        return [(name, value) for name, value in fields if name != "csrf_token"] + [("csrf_token", _csrf(page.body))]

    def submit_feedback(self) -> None:
        page: Final = self.visitor.get(self.public_path)
        _expect_status(page, 200, "GET public form")
        _expect("client_submission_id" in page.body, "the public page is not the feedback form")
        fields: Final = self._form_fields(page)
        reply: Final = self.visitor.post(self.public_path, fields)
        _expect_status(reply, 303, "POST feedback")
        _expect(urllib.parse.urlsplit(reply.location()).path.endswith("/thanks"), f"redirect {reply.location()!r}")
        thanks: Final = self.visitor.get(
            urllib.parse.urlsplit(reply.location()).path + "?" + urllib.parse.urlsplit(reply.location()).query
        )
        _expect_status(thanks, 200, "GET thanks")
        again: Final = self.visitor.post(self.public_path, fields)
        _expect_status(again, 303, "POST the same feedback again")
        _expect(
            urllib.parse.urlsplit(again.location()).path.endswith("/thanks"), "the repost is not answered with thanks"
        )

    def analytics(self) -> None:
        reply: Final = self.admin.get(f"/admin/events/{self.event_id}/analytics")
        _expect_status(reply, 200, "GET analytics")
        _expect(
            re.search(r'stat-value">\s*1\s*</span><span class="stat-label">Responses', reply.body) is not None,
            "the analytics page does not show 1 response",
        )

    def exports(self) -> None:
        csv_reply: Final = self.admin.get(f"/admin/events/{self.event_id}/export.csv")
        _expect_status(csv_reply, 200, "GET export.csv")
        rows: Final = list(csv.reader(io.StringIO(csv_reply.body.lstrip("﻿"))))
        _expect(len(rows) == 2, f"the CSV export has {len(rows)} rows, expected a header and one data row")
        json_reply: Final = self.admin.get(f"/admin/events/{self.event_id}/export.json")
        _expect_status(json_reply, 200, "GET export.json")
        submissions: Final = json.loads(json_reply.body).get("submissions")
        _expect(isinstance(submissions, list) and len(submissions) == 1, "the JSON export has not exactly 1 submission")  # pyright: ignore[reportUnknownArgumentType]

    def close_event(self) -> None:
        path: Final = f"/admin/events/{self.event_id}"
        detail: Final = self.admin.get(path)
        _expect_status(self.admin.post(f"{path}/close", [("csrf_token", _csrf(detail.body))]), 303, "POST close")
        closed: Final = self.visitor.get(self.public_path)
        _expect_status(closed, 200, "GET public URL of the closed event")
        _expect("no longer accepted" in closed.body, "the public page does not say that the event is closed")

    def security_headers(self) -> None:
        reply: Final = self.visitor.get(self.public_path)
        _expect("default-src" in reply.headers.get("content-security-policy", ""), "no Content-Security-Policy")
        _expect(reply.headers.get("referrer-policy") == "no-referrer", "Referrer-Policy is not no-referrer")
        _expect("noindex" in reply.headers.get("x-robots-tag", ""), "no X-Robots-Tag noindex")

    def nginx_log(self) -> None:
        log: Final = self.stack.logs("nginx")
        _expect("GET" in log or "POST" in log, "the nginx log has no access entries")
        _expect(self.access_token not in log, "the public token appears in the nginx log")
        addresses: Final = re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", log)
        _expect(not addresses, f"the nginx log contains IP addresses: {sorted(set(addresses))}")

    def steps(self) -> list[tuple[str, Step]]:
        return [
            ("home page with sign-in link", self.home_page),
            ("switch the language to German and back", self.switch_language),
            ("administrator login", self.login),
            ("create an event from a built-in template", self.create_event),
            ("publish the event and read the public URL", self.publish_event),
            ("submit feedback (and repeat it idempotently)", self.submit_feedback),
            ("analytics show one response", self.analytics),
            ("CSV and JSON exports", self.exports),
            ("close the event", self.close_event),
            ("security headers on a public page", self.security_headers),
            ("nginx log has no token and no client address", self.nginx_log),
        ]


def _run_walk(stack: Stack) -> int:
    walk: Final = Walk(stack)
    for name, step in walk.steps():
        started = time.monotonic()
        try:
            step()
        except (SmokeFailure, urllib.error.URLError, OSError, ValueError) as error:
            print(f"FAIL {name}: {error}")
            return 1
        print(f"PASS {name} ({time.monotonic() - started:.1f}s)")
    return 0


def _setup(stack: Stack) -> None:
    print("Building the image ...", flush=True)
    _ = stack.compose("build")
    print("Migrating a fresh database ...", flush=True)
    _ = stack.compose("run", "--rm", "app", "alembic", "upgrade", "head")
    print("Starting the stack ...", flush=True)
    _ = stack.compose("up", "-d", "--wait")
    print("Creating the administrator ...", flush=True)
    _ = stack.compose(
        "exec", "-T", "app", "training-feedback", "create-admin", ADMIN_NAME, "--password-stdin",
        stdin=stack.admin_password + "\n", capture=True,
    )  # fmt: skip
    _wait_for_nginx(Browser(stack.base_url))


def main() -> int:
    parser: Final = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument("--port", type=int, default=18080, help="host port of the smoke Nginx (default 18080)")
    args: Final = parser.parse_args()
    port: Final = int(args.port)
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            print(f"FAIL port {port} is already in use; choose another one with SMOKE_PORT", file=sys.stderr)
            return 2
    started: Final = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="feedback-smoke-") as directory:
        stack: Final = Stack(port, Path(directory))
        failed = True
        try:
            _setup(stack)
            failed = _run_walk(stack) != 0
        except subprocess.CalledProcessError as error:
            print(f"FAIL command {error.cmd[:8]} ... exited with {error.returncode}")
            print(error.stdout or "", error.stderr or "", sep="\n")
        except (SmokeFailure, OSError) as error:
            print(f"FAIL {error}")
        finally:
            if failed:
                print("\n--- app log ---\n" + stack.logs("app") + "\n--- nginx log ---\n" + stack.logs("nginx"))
            print("Removing the smoke project and its volume ...", flush=True)
            stack.teardown()
    print(f"{'FAILED' if failed else 'All steps passed'} in {time.monotonic() - started:.0f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
