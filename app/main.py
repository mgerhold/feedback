"""The FastAPI application: its lifespan, middleware, routes, and error pages."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from collections.abc import Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Final
from typing import Optional
from typing import cast

from fastapi import FastAPI
from fastapi import Request
from fastapi import status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.clock import Clock
from app.clock import SystemClock
from app.config import Settings
from app.config import get_settings
from app.context import AppContext
from app.context import app_context
from app.database import create_database_engine
from app.database import create_session_factory
from app.database import ensure_database_is_migrated
from app.errors import AuthenticationRequired
from app.errors import BuilderLocked
from app.errors import CsrfTokenInvalid
from app.logging_setup import configure_logging
from app.routers import admin
from app.routers import authentication
from app.routers import event_analytics
from app.routers import event_exports
from app.routers import event_sharing
from app.routers import events
from app.routers import health
from app.routers import home
from app.routers import language
from app.routers import privacy
from app.routers import public
from app.routers import question_library
from app.routers import questionnaire_templates
from app.routers import robots
from app.routers import settings as settings_routes
from app.security import PublicRateLimitMiddleware
from app.security import RequestBodyLimitMiddleware
from app.security import SecurityHeadersMiddleware
from app.services.authentication import delete_session_cookie
from app.services.authentication import login_url
from app.services.authentication import session_token
from app.services.builtin_content import ensure_builtin_content
from app.services.email import EmailSender
from app.services.email import SmtpSender
from app.services.localization import LanguageMiddleware
from app.services.localization import request_language
from app.services.localization import use_language
from app.services.notifications import NotificationScheduler
from app.services.public_rate_limit import PublicRateLimiter
from app.services.rate_limiting import LoginRateLimiter
from app.templating import create_templates
from app.templating import render
from app.templating import render_error_page

_STATIC_DIR = Path(__file__).resolve().parent / "static"

_LOGGER = logging.getLogger(__name__)


def _seed_builtin_content(context: AppContext) -> None:
    with context.session_factory() as session:
        _ = ensure_builtin_content(session, context.clock)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Check the database before serving, run the background tasks, and release everything on shutdown.

    The notification scheduler runs only when email is configured. It is
    stopped before the database engine is disposed of.
    """
    context: Final = app_context(app)
    await asyncio.to_thread(ensure_database_is_migrated, context.engine, context.settings.database_path)
    await asyncio.to_thread(_seed_builtin_content, context)
    scheduler: Final = NotificationScheduler(context)
    app.state.notification_scheduler = scheduler
    if context.settings.email_enabled:
        scheduler.start()
    _LOGGER.info("%s started", context.settings.app_name)
    try:
        yield
    finally:
        await scheduler.stop()
        await asyncio.to_thread(context.engine.dispose)


async def _http_error_page(request: Request, exc: Exception) -> HTMLResponse:
    """Show an error page for 404 and the other HTTP errors that routes raise."""
    status_code: Final = exc.status_code if isinstance(exc, StarletteHTTPException) else 500
    headers: Final = exc.headers if isinstance(exc, StarletteHTTPException) else None
    return render_error_page(request, status_code, headers)


def _is_path_error(error: object) -> bool:
    """Whether a FastAPI validation error, `{"loc": ("path", name), ...}`, concerns a path parameter."""
    location: Final = cast(dict[str, object], error).get("loc") if isinstance(error, dict) else None
    return isinstance(location, tuple | list) and cast(Sequence[object], location)[:1] in (("path",), ["path"])


async def _validation_error_page(request: Request, exc: Exception) -> HTMLResponse:
    """Show the 404 page for an invalid path parameter and the 400 page for other invalid input."""
    errors: Final[Sequence[object]] = exc.errors() if isinstance(exc, RequestValidationError) else ()
    in_path: Final = any(_is_path_error(error) for error in errors)
    return render_error_page(request, status.HTTP_404_NOT_FOUND if in_path else status.HTTP_400_BAD_REQUEST)


async def _internal_error_page(request: Request, exc: Exception) -> HTMLResponse:
    """Show a generic error page for unexpected errors. Starlette logs the exception itself.

    Starlette calls this handler outside of all middleware, so the language
    of the request is determined here once more.
    """
    language: Final = request_language(request, app_context(request.app).settings.default_language)
    with use_language(language):
        return render(request, "errors/500.html", status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)


async def _login_required(request: Request, exc: Exception) -> RedirectResponse:
    """Send a visitor of an admin page without a valid session to the login page.

    After the login, a GET request returns to the page it came from.
    """
    settings: Final = app_context(request.app).settings
    next_path: Final = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    response: Final = RedirectResponse(
        login_url(next_path if request.method in {"GET", "HEAD"} else None),
        status_code=status.HTTP_303_SEE_OTHER,
    )
    if session_token(request, settings) is not None:
        delete_session_cookie(response, settings)
    return response


async def _builder_locked_page(request: Request, exc: Exception) -> HTMLResponse:
    """Explain that a questionnaire cannot be edited any more (409), with links to what the administrator can do."""
    response: Final = render(
        request,
        "admin/builder/locked.html",
        {"locked": exc, "active_nav": exc.active_nav if isinstance(exc, BuilderLocked) else ""},
        status_code=status.HTTP_409_CONFLICT,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


async def _csrf_error_page(request: Request, exc: Exception) -> HTMLResponse:
    return render(request, "errors/csrf.html", status_code=status.HTTP_403_FORBIDDEN)


def create_app(
    settings: Optional[Settings] = None,
    clock: Optional[Clock] = None,
    email_sender: Optional[EmailSender] = None,
) -> FastAPI:
    """Create the application. Tests pass their own settings, clock, and email sender."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    engine: Final = create_database_engine(settings.database_path)
    app_clock: Final[Clock] = clock or SystemClock()
    app: Final = FastAPI(title=settings.app_name, lifespan=_lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.context = AppContext(
        settings=settings,
        engine=engine,
        session_factory=create_session_factory(engine),
        templates=create_templates(settings),
        clock=app_clock,
        login_rate_limiter=LoginRateLimiter(app_clock),
        email_sender=email_sender or SmtpSender(settings),
    )
    # The last middleware added runs first: headers wrap everything, and the
    # rate limit and body limit pages are rendered in the request’s language.
    app.add_middleware(RequestBodyLimitMiddleware, max_body_bytes=settings.max_request_body_bytes)
    app.add_middleware(
        PublicRateLimitMiddleware,
        limiter=PublicRateLimiter(app_clock),
        trusted_proxy_count=settings.trusted_proxy_count,
    )
    app.add_middleware(LanguageMiddleware, default_language=settings.default_language)
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.secure_cookies)
    app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")
    app.include_router(health.ROUTER)
    app.include_router(home.ROUTER)
    app.include_router(language.ROUTER)
    app.include_router(authentication.ROUTER)
    app.include_router(admin.ROUTER)
    app.include_router(privacy.ROUTER)
    app.include_router(robots.ROUTER)
    app.include_router(events.ROUTER)
    app.include_router(event_sharing.ROUTER)
    app.include_router(event_analytics.ROUTER)
    app.include_router(event_exports.ROUTER)
    app.include_router(public.ROUTER)
    app.include_router(question_library.ROUTER)
    app.include_router(questionnaire_templates.ROUTER)
    app.include_router(settings_routes.ROUTER)
    app.add_exception_handler(AuthenticationRequired, _login_required)
    app.add_exception_handler(BuilderLocked, _builder_locked_page)
    app.add_exception_handler(CsrfTokenInvalid, _csrf_error_page)
    app.add_exception_handler(StarletteHTTPException, _http_error_page)
    app.add_exception_handler(RequestValidationError, _validation_error_page)
    app.add_exception_handler(Exception, _internal_error_page)
    return app


APP = create_app()
