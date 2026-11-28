import logging
import sys
from typing import Final

import pytest

from app.logging_setup import PrivacyLogFilter
from app.logging_setup import configure_logging
from app.logging_setup import redact_public_paths

_TOKEN: Final = "7km4-9w3d-x8nf-2j6r-p5tc"


def _record(name: str, message: str, *args: object) -> logging.LogRecord:
    return logging.LogRecord(name, logging.INFO, __file__, 1, message, args, None)


def test_uvicorn_access_record_loses_client_and_token() -> None:
    record: Final = _record(
        "uvicorn.access",
        '%s - "%s %s HTTP/%s" %d',
        "203.0.113.7:51234",
        "POST",
        f"/e/rust-embedded-linux/{_TOKEN}?lang=de",
        "1.1",
        200,
    )
    assert PrivacyLogFilter().filter(record)
    message: Final = record.getMessage()
    assert message == '- - "POST /e/[redacted] HTTP/1.1" 200'
    assert "203.0.113.7" not in message
    assert _TOKEN not in message


def test_other_paths_stay_readable_in_access_log() -> None:
    record: Final = _record("uvicorn.access", '%s - "%s %s HTTP/%s" %d', "203.0.113.7:1", "GET", "/admin", "1.1", 200)
    assert PrivacyLogFilter().filter(record)
    assert record.getMessage() == '- - "GET /admin HTTP/1.1" 200'


def test_other_records_have_tokens_redacted() -> None:
    record: Final = _record("app.example", "could not handle %s for %s", f"/e/event/{_TOKEN}", "someone")
    assert PrivacyLogFilter().filter(record)
    assert record.getMessage() == "could not handle /e/[redacted] for someone"


def test_records_without_tokens_are_unchanged() -> None:
    record: Final = _record("app.example", "%s started", "Training Feedback")
    assert PrivacyLogFilter().filter(record)
    assert record.args == ("Training Feedback",)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f'"GET /e/slug/{_TOKEN} HTTP/1.1"', '"GET /e/[redacted] HTTP/1.1"'),
        (f"/e/slug/{_TOKEN}/submit", "/e/[redacted]"),
        ("/e/slug", "/e/slug"),
        ("/events/1", "/events/1"),
    ],
)
def test_redact_public_paths(text: str, expected: str) -> None:
    assert redact_public_paths(text) == expected


def test_configure_logging_sets_level_and_filters(caplog: pytest.LogCaptureFixture) -> None:
    configure_logging("DEBUG")
    assert logging.getLogger("app").level == logging.DEBUG
    access_logger: Final = logging.getLogger("uvicorn.access")
    assert any(isinstance(item, PrivacyLogFilter) for item in access_logger.filters)
    configure_logging("WARNING")  # Calling it again adds no second filter.
    assert sum(isinstance(item, PrivacyLogFilter) for item in access_logger.filters) == 1
    assert logging.getLogger("app").level == logging.WARNING
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        access_logger.info('%s - "%s %s HTTP/%s" %d', "198.51.100.1:5", "GET", f"/e/x/{_TOKEN}", "1.1", 200)
    assert "198.51.100.1" not in caplog.text
    assert _TOKEN not in caplog.text
    configure_logging("INFO")


def test_exception_text_has_tokens_and_addresses_redacted() -> None:
    message: Final = f"upstream failed for 203.0.113.7 GET /e/event/{_TOKEN} from 2001:db8::1"
    try:
        raise RuntimeError(message)  # noqa: TRY301
    except RuntimeError:
        record: Final = logging.LogRecord("app.example", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
    assert PrivacyLogFilter().filter(record)
    text: Final = logging.Formatter().format(record)
    assert "RuntimeError" in text
    assert "203.0.113.7" not in text
    assert "2001:db8" not in text
    assert _TOKEN not in text
    assert "/e/[redacted]" in text
