"""Translations, language selection, locale-aware formatting, and bilingual administrator content.

Application texts come from the gettext catalogs in `app/locales`. The `.po`
files are compiled in memory when they are first needed, so no compiled
`.mo` files have to be built or kept in sync.

The language of the current request or background job lives in a context
variable. `LanguageMiddleware` sets it for each request, and
`use_language()` sets it for code outside a request, such as emails.
"""

import re
from collections.abc import Callable
from collections.abc import Generator
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
from datetime import datetime
from datetime import time
from datetime import tzinfo
from functools import cache
from io import BytesIO
from pathlib import Path
from typing import Final
from typing import Literal
from typing import Optional
from typing import cast
from typing import final

from babel import Locale
from babel import dates
from babel import numbers
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.support import Translations
from jinja2 import Environment
from jinja2 import pass_context
from jinja2.runtime import Context
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp
from starlette.types import Receive
from starlette.types import Scope
from starlette.types import Send

from app.config import SUPPORTED_LANGUAGES
from app.config import Language
from app.errors import NaiveDatetime

type DateTimeFormat = Literal["short", "medium", "long", "full"]

LOCALES_DIR = Path(__file__).resolve().parent.parent / "locales"
LANGUAGE_COOKIE = "language"
_DOMAIN = "messages"
_FALLBACK_LANGUAGE: Language = "en"
# A browser sends a handful of entries; anything far beyond that is ignored.
_MAX_ACCEPT_LANGUAGE_ENTRIES = 32
_LANGUAGE_RANGE_PATTERN = re.compile(r"^(?:\*|[A-Za-z]{1,8}(?:[-_][A-Za-z0-9]{1,8})*)$")
_QUALITY_PATTERN = re.compile(r"^q=(?:0(?:\.\d{0,3})?|1(?:\.0{0,3})?)$", re.IGNORECASE)

_CURRENT_LANGUAGE: ContextVar[Language] = ContextVar("current_language", default=_FALLBACK_LANGUAGE)


def _load_catalog(language: Language) -> Translations:
    po_path: Final = LOCALES_DIR / language / "LC_MESSAGES" / f"{_DOMAIN}.po"
    with po_path.open("rb") as po_file:
        catalog: Final = read_po(po_file, locale=language, domain=_DOMAIN)
    buffer: Final = BytesIO()
    write_mo(buffer, catalog, use_fuzzy=False)
    _ = buffer.seek(0)
    return Translations(buffer, domain=_DOMAIN)


@cache
def translations(language: Language) -> Translations:
    """Return the compiled catalog of a language. Each catalog is read once per process."""
    return _load_catalog(language)


def as_language(value: Optional[str]) -> Optional[Language]:
    """Return the value as a supported language code, or `None` if it is not one."""
    for language in SUPPORTED_LANGUAGES:
        if value == language:
            return language
    return None


def current_language() -> Language:
    return _CURRENT_LANGUAGE.get()


@contextmanager
def use_language(language: Language) -> Generator[None]:
    """Translate and format in the given language inside the block."""
    token: Final = _CURRENT_LANGUAGE.set(language)
    try:
        yield
    finally:
        _CURRENT_LANGUAGE.reset(token)


def gettext(message: str) -> str:
    return translations(current_language()).gettext(message)


def ngettext(singular: str, plural: str, n: int) -> str:
    return translations(current_language()).ngettext(singular, plural, n)


def pgettext(context: str, message: str) -> str:
    return str(translations(current_language()).pgettext(context, message))


def npgettext(context: str, singular: str, plural: str, n: int) -> str:
    return translations(current_language()).npgettext(context, singular, plural, n)


_ = gettext


def parse_accept_language(header: str) -> list[tuple[str, float]]:
    """Return the language ranges of an `Accept-Language` header, most preferred first.

    Malformed entries are skipped. Entries with weight zero mean “not
    acceptable” and are dropped. Entries with equal weight keep their order.
    """
    entries: list[tuple[str, float]] = []
    for part in header.split(",")[:_MAX_ACCEPT_LANGUAGE_ENTRIES]:
        fields: list[str] = [field.strip() for field in part.split(";")]
        language_range: str = fields[0]
        if not _LANGUAGE_RANGE_PATTERN.fullmatch(language_range):
            continue
        quality = 1.0
        parameters: list[str] = [field for field in fields[1:] if field]
        if parameters:
            if len(parameters) > 1 or not _QUALITY_PATTERN.fullmatch(parameters[0]):
                continue
            quality = float(parameters[0][2:])
        if quality > 0:
            entries.append((language_range, quality))
    return sorted(entries, key=lambda entry: entry[1], reverse=True)


def negotiate_language(accept_language: Optional[str], default: Language) -> Language:
    """Pick the supported language the browser prefers most, so that `de-AT` gives German, or `default`."""
    if not accept_language:
        return default
    for language_range, _quality in parse_accept_language(accept_language):
        if language_range == "*":
            return default
        primary: str = re.split(r"[-_]", language_range, maxsplit=1)[0].lower()
        language: Optional[Language] = as_language(primary)
        if language is not None:
            return language
    return default


def resolve_language(cookie_value: Optional[str], accept_language: Optional[str], default: Language) -> Language:
    """Return the interface language: a valid cookie wins, then the browser’s preferences, then `default`."""
    from_cookie: Final = as_language(cookie_value)
    if from_cookie is not None:
        return from_cookie
    return negotiate_language(accept_language, default)


def request_language(connection: HTTPConnection, default: Language) -> Language:
    """Return the interface language of a request from its language cookie and `Accept-Language` header."""
    return resolve_language(
        connection.cookies.get(LANGUAGE_COOKIE),
        connection.headers.get("accept-language"),
        default,
    )


@final
class LanguageMiddleware:
    """Sets the language of each HTTP request and keeps it in `request.state.language`."""

    def __init__(self, app: ASGIApp, default_language: Language) -> None:
        self.app: Final = app
        self.default_language: Final = default_language

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        connection: Final = HTTPConnection(scope)
        language: Final = request_language(connection, self.default_language)
        connection.state.language = language
        with use_language(language):
            await self.app(scope, receive, send)


def _require_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise NaiveDatetime("only timezone-aware datetimes can be formatted")
    return value


def format_datetime(
    value: datetime,
    timezone: tzinfo,
    format: DateTimeFormat = "medium",
    language: Optional[Language] = None,
) -> str:
    """Format a point in time as date and time in the display time zone."""
    return dates.format_datetime(
        _require_aware(value),
        format,
        tzinfo=timezone,
        locale=language or current_language(),
    )


def format_date(
    value: date | datetime,
    timezone: tzinfo,
    format: DateTimeFormat = "medium",
    language: Optional[Language] = None,
) -> str:
    """Format a calendar date. A datetime is first converted to the display time zone."""
    day: Final = _require_aware(value).astimezone(timezone).date() if isinstance(value, datetime) else value
    return dates.format_date(day, format, locale=language or current_language())


def format_time(
    value: datetime,
    timezone: tzinfo,
    format: DateTimeFormat = "short",
    language: Optional[Language] = None,
) -> str:
    """Format the time of day of a point in time in the display time zone."""
    local: Final[time] = _require_aware(value).astimezone(timezone).timetz()
    return dates.format_time(local, format, locale=language or current_language())


def format_number(value: float, decimal_places: Optional[int] = None, language: Optional[Language] = None) -> str:
    """Format a number with the locale’s separators, with a fixed number of decimals if given."""
    pattern: Final = (
        None if decimal_places is None else "#,##0" + ("." + "0" * decimal_places if decimal_places else "")
    )
    return numbers.format_decimal(value, format=pattern, locale=language or current_language())


def format_percent(fraction: float, decimal_places: int = 0, language: Optional[Language] = None) -> str:
    """Format a fraction such as 0.25 as a percentage in the locale’s style, for example `25 %` in German."""
    locale: Final = Locale.parse(language or current_language())
    pattern = locale.percent_formats[None].pattern
    if decimal_places:
        last_digit: Final = pattern.rfind("0")
        pattern = f"{pattern[: last_digit + 1]}.{'0' * decimal_places}{pattern[last_digit + 1 :]}"
    return numbers.format_percent(fraction, format=pattern, locale=locale)


def pick_localized(english: Optional[str], german: Optional[str], language: Optional[Language] = None) -> str:
    """Return the variant of administrator content in the language, or the other variant if it is empty."""
    preferred, other = (german, english) if (language or current_language()) == "de" else (english, german)
    for text in (preferred, other):
        if text is not None and text.strip():
            return text
    return ""


def localized(variants: Optional[Mapping[str, object]], language: Optional[Language] = None) -> str:
    """Pick from a `{"en": ..., "de": ...}` mapping of administrator content, falling back to the other language."""
    if variants is None:
        return ""
    english: Final = variants.get("en")
    german: Final = variants.get("de")
    return pick_localized(
        english if isinstance(english, str) else None,
        german if isinstance(german, str) else None,
        language,
    )


def install_i18n(environment: Environment, timezone: tzinfo) -> None:
    """Connect a Jinja environment to the translations and add the formatting filters.

    The environment must have the `jinja2.ext.i18n` extension. Templates then
    use `{% trans %}`, `_()`, `gettext()`, `ngettext()`, and `pgettext()`,
    and the filters `datetime`, `date`, `time`, `number`, `percent`, and
    `localized`.
    """
    environment.install_gettext_callables(  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
        gettext=gettext,
        ngettext=ngettext,
        pgettext=pgettext,
        npgettext=npgettext,
        newstyle=True,
    )

    # The filters take the context only so that Jinja never evaluates them
    # at compile time: their result depends on the language of the request.
    @pass_context
    def datetime_filter(_context: Context, value: datetime, format: DateTimeFormat = "medium") -> str:
        return format_datetime(value, timezone, format)

    @pass_context
    def date_filter(_context: Context, value: date | datetime, format: DateTimeFormat = "medium") -> str:
        return format_date(value, timezone, format)

    @pass_context
    def time_filter(_context: Context, value: datetime, format: DateTimeFormat = "short") -> str:
        return format_time(value, timezone, format)

    @pass_context
    def number_filter(_context: Context, value: float, decimal_places: Optional[int] = None) -> str:
        return format_number(value, decimal_places)

    @pass_context
    def percent_filter(_context: Context, fraction: float, decimal_places: int = 0) -> str:
        return format_percent(fraction, decimal_places)

    @pass_context
    def localized_filter(_context: Context, variants: Optional[Mapping[str, object]]) -> str:
        return localized(variants)

    # Jinja leaves `filters` unannotated, so its type is inferred from the
    # built-in filters alone and does not admit new ones.
    filters: Final = cast(dict[str, Callable[..., str]], environment.filters)
    filters.update({
        "datetime": datetime_filter,
        "date": date_filter,
        "time": time_filter,
        "number": number_filter,
        "percent": percent_filter,
        "localized": localized_filter,
    })
