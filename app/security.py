"""HTTP protections: security headers, request body limits, and rate limiting of the public pages."""

from typing import Final
from typing import final

from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.types import ASGIApp
from starlette.types import Message
from starlette.types import Receive
from starlette.types import Scope
from starlette.types import Send

from app.services.client_ip import client_address
from app.services.public_rate_limit import PublicRateLimiter
from app.services.public_rate_limit import public_token_segment
from app.services.public_rate_limit import retry_after_seconds
from app.templating import render_error_page

# Everything comes from this site. There are no inline scripts or styles, and
# no page may be framed. Images may be data URLs (QR codes, icons).
CONTENT_SECURITY_POLICY = "; ".join((
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self' data:",
    "font-src 'self'",
    "connect-src 'self'",
    "manifest-src 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    "base-uri 'none'",
))
PERMISSIONS_POLICY = (
    "accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), microphone=(), payment=(), usb=()"
)
HSTS_VALUE = "max-age=31536000"
ROBOTS_VALUE = "noindex, nofollow"

PUBLIC_FORM_PREFIX = "/e/"
# Pages that must never be stored by a browser or a proxy cache: they hold
# answers, administrator data, or capability URLs.
_NO_STORE_PREFIXES: Final = ("/admin", PUBLIC_FORM_PREFIX)

_BASE_HEADERS: Final = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": PERMISSIONS_POLICY,
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def _has_prefix(path: str, prefix: str) -> bool:
    """Whether the path is the prefix itself or lies below it."""
    return path.startswith(prefix) if prefix.endswith("/") else path == prefix or path.startswith(prefix + "/")


@final
class SecurityHeadersMiddleware:
    """Adds the security headers to every HTTP response. Headers that a route set itself are kept."""

    def __init__(self, app: ASGIApp, hsts: bool) -> None:
        self.app: Final = app
        self.hsts: Final = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: Final[str] = scope["path"]
        no_store: Final = any(_has_prefix(path, prefix) for prefix in _NO_STORE_PREFIXES)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers: Final = MutableHeaders(scope=message)
                for name, value in _BASE_HEADERS.items():
                    _ = headers.setdefault(name, value)
                headers["X-Robots-Tag"] = ROBOTS_VALUE
                if self.hsts:
                    _ = headers.setdefault("Strict-Transport-Security", HSTS_VALUE)
                if no_store:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)


@final
class RequestBodyTooLarge(HTTPException):
    """The request body is larger than the configured limit."""

    def __init__(self) -> None:
        super().__init__(status_code=413, headers={"Connection": "close"})


@final
class RequestBodyLimitMiddleware:
    """Rejects request bodies larger than `max_body_bytes` with 413.

    A declared `Content-Length` above the limit is rejected before the
    application runs. A body without one (chunked) is counted while it is
    read, and reading fails with `RequestBodyTooLarge` once it exceeds the
    limit, which the error handlers turn into the same error page.
    """

    def __init__(self, app: ASGIApp, max_body_bytes: int) -> None:
        self.app: Final = app
        self.max_body_bytes: Final = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request: Final = Request(scope)
        declared_length: Final = request.headers.get("content-length", "")
        if declared_length.isdigit() and int(declared_length) > self.max_body_bytes:
            await render_error_page(request, 413, {"Connection": "close"})(scope, receive, send)
            return

        received = 0
        response_started = False

        async def receive_with_limit() -> Message:
            nonlocal received
            message: Final = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_bytes:
                    raise RequestBodyTooLarge
            return message

        async def send_tracking_start(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive_with_limit, send_tracking_start)
        except RequestBodyTooLarge:
            # Normally the exception handlers render the page. This catches
            # bodies read outside of them, as long as no response was started.
            if response_started:
                raise
            await render_error_page(request, 413, {"Connection": "close"})(scope, receive, send)


@final
class PublicRateLimitMiddleware:
    """Applies `PublicRateLimiter` to every request below the public form prefix and answers 429 beyond it."""

    def __init__(self, app: ASGIApp, limiter: PublicRateLimiter, trusted_proxy_count: int) -> None:
        self.app: Final = app
        self.limiter: Final = limiter
        self.trusted_proxy_count: Final = trusted_proxy_count

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not _has_prefix(scope["path"], PUBLIC_FORM_PREFIX):
            await self.app(scope, receive, send)
            return
        request: Final = Request(scope)
        client: Final = client_address(request, self.trusted_proxy_count)
        wait: Final = self.limiter.acquire(client, public_token_segment(request.url.path))
        if wait > 0:
            headers: Final = {"Retry-After": str(retry_after_seconds(wait))}
            await render_error_page(request, 429, headers)(scope, receive, send)
            return
        await self.app(scope, receive, send)
