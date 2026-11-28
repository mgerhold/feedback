"""Logging configuration that keeps public access tokens and client addresses out of the logs."""

import logging
import re
from typing import Final
from typing import final

from app.config import LogLevel

# `/e/{slug}/{token}` and anything after it, up to whitespace or a quote.
_PUBLIC_PATH_PATTERN: Final = re.compile(r"/e/[^/\s\"'?#]+/[^\s\"']*")
# IPv4 addresses, and IPv6 addresses in full or compressed (`::`) form.
_HEX_GROUP: Final = r"[0-9a-fA-F]{1,4}"
_IPV4: Final = r"\d{1,3}(?:\.\d{1,3}){3}"
_IPV6_FULL: Final = rf"(?:{_HEX_GROUP}:){{7}}{_HEX_GROUP}"
_IPV6_COMPRESSED: Final = rf"(?:{_HEX_GROUP}:){{0,6}}(?:{_HEX_GROUP})?::(?:{_HEX_GROUP}:){{0,6}}(?:{_HEX_GROUP})?"
_CLIENT_ADDRESS_PATTERN: Final = re.compile(rf"(?<![\w.])(?:{_IPV4}|{_IPV6_FULL}|{_IPV6_COMPRESSED})(?![\w.])")
REDACTED_PUBLIC_PATH = "/e/[redacted]"
REDACTED_CLIENT = "-"
_UVICORN_ACCESS_LOGGER = "uvicorn.access"
# Uvicorn’s access log record: (client address, method, path, HTTP version, status code).
_UVICORN_ACCESS_ARGUMENT_COUNT = 5


def redact_public_paths(text: str) -> str:
    """Replace every public feedback path, which holds an access token, with a placeholder."""
    return _PUBLIC_PATH_PATTERN.sub(REDACTED_PUBLIC_PATH, text)


def redact_client_addresses(text: str) -> str:
    """Replace every IP address with the client placeholder."""
    return _CLIENT_ADDRESS_PATTERN.sub(REDACTED_CLIENT, text)


@final
class PrivacyLogFilter(logging.Filter):
    """Removes client addresses and public access tokens from log records.

    Uvicorn’s access log records are rewritten field by field. Every other
    record has public paths redacted in its formatted message.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args: Final = record.args
        if (
            record.name == _UVICORN_ACCESS_LOGGER
            and isinstance(args, tuple)
            and len(args) == _UVICORN_ACCESS_ARGUMENT_COUNT
        ):
            _client, method, path, http_version, status_code = args
            record.args = (REDACTED_CLIENT, method, redact_public_paths(str(path)), http_version, status_code)
            return True
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact_client_addresses(redact_public_paths(record.exc_text))
        message: Final = record.getMessage()
        redacted: Final = redact_public_paths(message)
        if redacted != message:
            record.msg = redacted
            record.args = None
        return True


_PRIVACY_FILTER: Final = PrivacyLogFilter()
_FILTERED_LOGGERS: Final = (_UVICORN_ACCESS_LOGGER, "uvicorn.error")


def configure_logging(level: LogLevel) -> None:
    """Set up the log format and level, and filter tokens and client addresses from the logs.

    Uvicorn configures its own loggers before it loads the application, so the
    filter is added to them here. A filter on a logger only sees records
    logged on that logger, so it is also added to each root handler.
    """
    logging.basicConfig(format="%(levelname)s:  %(name)s: %(message)s")
    logging.getLogger("app").setLevel(level)
    for name in _FILTERED_LOGGERS:
        logger: logging.Logger = logging.getLogger(name)
        if _PRIVACY_FILTER not in logger.filters:
            logger.addFilter(_PRIVACY_FILTER)
    for handler in logging.getLogger().handlers:
        if _PRIVACY_FILTER not in handler.filters:
            handler.addFilter(_PRIVACY_FILTER)
