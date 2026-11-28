"""The objects that live as long as the application, and the FastAPI dependencies that hand them out."""

from collections.abc import Generator
from dataclasses import dataclass
from typing import Annotated
from typing import Final
from typing import final

from fastapi import Depends
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker
from starlette.applications import Starlette
from starlette.requests import HTTPConnection
from starlette.templating import Jinja2Templates

from app.clock import Clock
from app.config import Settings
from app.services.email import EmailSender
from app.services.rate_limiting import LoginRateLimiter


@final
@dataclass(frozen=True)
class AppContext:
    """Everything a request handler needs from the running application, kept in `app.state.context`."""

    settings: Settings
    engine: Engine
    session_factory: sessionmaker[Session]
    templates: Jinja2Templates
    clock: Clock
    login_rate_limiter: LoginRateLimiter
    email_sender: EmailSender


def app_context(app: Starlette) -> AppContext:
    """Return the context of an application made by `create_app()`."""
    context: Final[object] = app.state.context
    if not isinstance(context, AppContext):
        raise TypeError("the application has no AppContext; create it with create_app()")
    return context


def get_app_context(connection: HTTPConnection) -> AppContext:
    return app_context(connection.app)


def get_settings(connection: HTTPConnection) -> Settings:
    return get_app_context(connection).settings


def get_clock(connection: HTTPConnection) -> Clock:
    return get_app_context(connection).clock


def get_login_rate_limiter(connection: HTTPConnection) -> LoginRateLimiter:
    return get_app_context(connection).login_rate_limiter


def get_session(connection: HTTPConnection) -> Generator[Session]:
    """Yield a session for one request. Writes go through `write_transaction()`."""
    with get_app_context(connection).session_factory() as session:
        yield session


SettingsDep = Annotated[Settings, Depends(get_settings)]
ClockDep = Annotated[Clock, Depends(get_clock)]
SessionDep = Annotated[Session, Depends(get_session)]
LoginRateLimiterDep = Annotated[LoginRateLimiter, Depends(get_login_rate_limiter)]
