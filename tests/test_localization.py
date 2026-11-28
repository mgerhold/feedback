import subprocess  # noqa: S404 (runs the Babel extractor)
import sys
from datetime import UTC
from datetime import date
from datetime import datetime
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

import pytest
from babel.messages.pofile import read_po
from jinja2 import Environment

from app.config import SUPPORTED_LANGUAGES
from app.config import Language
from app.errors import NaiveDatetime
from app.services.localization import LOCALES_DIR
from app.services.localization import current_language
from app.services.localization import format_date
from app.services.localization import format_datetime
from app.services.localization import format_number
from app.services.localization import format_percent
from app.services.localization import format_time
from app.services.localization import gettext
from app.services.localization import install_i18n
from app.services.localization import localized
from app.services.localization import negotiate_language
from app.services.localization import ngettext
from app.services.localization import npgettext
from app.services.localization import parse_accept_language
from app.services.localization import pgettext
from app.services.localization import pick_localized
from app.services.localization import resolve_language
from app.services.localization import use_language

_PROJECT_ROOT: Final = Path(__file__).resolve().parent.parent
_BERLIN: Final = ZoneInfo("Europe/Berlin")
_MOMENT: Final = datetime(2026, 11, 28, 23, 30, tzinfo=UTC)


def test_parse_accept_language_orders_by_weight() -> None:
    assert parse_accept_language("en;q=0.5, de-AT, fr;q=0.8, it;q=0") == [
        ("de-AT", 1.0),
        ("fr", 0.8),
        ("en", 0.5),
    ]


def test_parse_accept_language_skips_malformed_entries() -> None:
    assert parse_accept_language("de;q=2, ;q=0.5, en;foo=bar, <script>, fr;q=0.3, es;q=abc") == [("fr", 0.3)]


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("de-DE", "de"),
        ("de-AT,en;q=0.5", "de"),
        ("de-CH", "de"),
        ("de_DE", "de"),
        ("DE", "de"),
        ("fr-FR, de;q=0.7, en;q=0.9", "en"),
        ("en-US,en;q=0.9,de;q=0.8", "en"),
        ("fr, it", "en"),
        ("fr, *;q=0.5", "en"),
        ("en;q=0, de;q=0.1", "de"),
        ("", "en"),
    ],
)
def test_negotiate_language(header: str, expected: Language) -> None:
    assert negotiate_language(header, default="en") == expected


def test_negotiate_language_uses_the_configured_default() -> None:
    assert negotiate_language("fr", default="de") == "de"
    assert negotiate_language(None, default="de") == "de"


def test_cookie_wins_over_the_browser() -> None:
    assert resolve_language("en", "de-DE", default="de") == "en"
    assert resolve_language("de", "en-US", default="en") == "de"


def test_invalid_cookie_is_ignored() -> None:
    assert resolve_language("fr", "de-DE", default="en") == "de"
    assert resolve_language("", None, default="en") == "en"


def test_language_defaults_to_english_outside_a_request() -> None:
    assert current_language() == "en"


def test_translations_follow_the_current_language() -> None:
    with use_language("de"):
        assert current_language() == "de"
        assert gettext("Page not found") == "Seite nicht gefunden"
    assert gettext("Page not found") == "Page not found"


def test_missing_translation_falls_back_to_english() -> None:
    with use_language("de"):
        assert gettext("A text that nobody translated") == "A text that nobody translated"
        assert ngettext("one answer", "%(num)d answers", 1) == "one answer"
        assert ngettext("one answer", "%(num)d answers", 2) == "%(num)d answers"
        assert pgettext("button", "Save") == "Save"
        assert npgettext("results", "one answer", "%(num)d answers", 3) == "%(num)d answers"


@pytest.mark.i18n
@pytest.mark.parametrize("language", SUPPORTED_LANGUAGES)
def test_catalogs_cover_all_source_texts(language: Language, tmp_path: Path) -> None:
    """Every extracted text is in each catalog, and the German one translates all of them."""
    template: Final = tmp_path / "messages.pot"
    _ = subprocess.run(  # noqa: S603 (fixed arguments)
        [
            sys.executable,
            "-m",
            "babel.messages.frontend",
            "--quiet",
            "extract",
            f"--mapping-file={_PROJECT_ROOT / 'babel.cfg'}",
            f"--output-file={template}",
            str(_PROJECT_ROOT),
        ],
        check=True,
        cwd=_PROJECT_ROOT,
    )
    with template.open("rb") as template_file:
        source_ids: Final = {
            message.id if isinstance(message.id, str) else message.id[0]
            for message in read_po(template_file)
            if message.id
        }
    with (LOCALES_DIR / language / "LC_MESSAGES" / "messages.po").open("rb") as po_file:
        catalog: Final = read_po(po_file)
    catalog_ids: Final = {
        message.id if isinstance(message.id, str) else message.id[0] for message in catalog if message.id
    }
    assert source_ids
    assert source_ids <= catalog_ids, "run `just i18n-update`"
    if language == "de":
        untranslated: Final = [
            message.id for message in catalog if message.id and (not message.string or message.fuzzy)
        ]
        assert untranslated == []


def test_pick_localized_falls_back_to_the_other_variant() -> None:
    assert pick_localized("Hello", "Hallo", "de") == "Hallo"
    assert pick_localized("Hello", "Hallo", "en") == "Hello"
    assert pick_localized("Hello", None, "de") == "Hello"
    assert pick_localized("Hello", "  ", "de") == "Hello"
    assert pick_localized(None, "Hallo", "en") == "Hallo"
    assert pick_localized(None, None, "en") == ""
    with use_language("de"):
        assert pick_localized("Hello", "Hallo") == "Hallo"


def test_localized_mapping() -> None:
    assert localized({"en": "Pace", "de": "Tempo"}, "de") == "Tempo"
    assert localized({"de": "Tempo"}, "en") == "Tempo"
    assert localized({"en": "", "de": 3}, "en") == ""
    assert localized(None, "en") == ""


def test_format_datetime_uses_the_display_time_zone() -> None:
    assert format_datetime(_MOMENT, _BERLIN, "short", language="de") == "29.11.26, 00:30"
    assert format_datetime(_MOMENT, UTC, "medium", language="en") == "Nov 28, 2026, 11:30:00 PM"


def test_format_date_and_time() -> None:
    assert format_date(_MOMENT, _BERLIN, language="de") == "29.11.2026"
    assert format_date(date(2026, 3, 2), _BERLIN, "long", language="en") == "March 2, 2026"
    assert format_time(_MOMENT, _BERLIN, language="de") == "00:30"


def test_formatting_rejects_naive_datetimes() -> None:
    naive: Final = datetime(2026, 11, 28, 12, 0)  # noqa: DTZ001
    with pytest.raises(NaiveDatetime):
        _ = format_datetime(naive, UTC)
    with pytest.raises(NaiveDatetime):
        _ = format_date(naive, UTC)


def test_format_numbers_and_percentages() -> None:
    assert format_number(1234.5, language="de") == "1.234,5"
    assert format_number(1234.5, language="en") == "1,234.5"
    assert format_number(4.0, decimal_places=2, language="de") == "4,00"
    assert format_number(3.7, decimal_places=0, language="en") == "4"
    assert format_percent(0.256, language="de") == "26 %"
    assert format_percent(0.256, decimal_places=1, language="en") == "25.6%"
    assert format_percent(0.5, decimal_places=1, language="de") == "50,0 %"


def test_jinja_integration() -> None:
    environment: Final = Environment(autoescape=True, extensions=["jinja2.ext.i18n"])
    install_i18n(environment, _BERLIN)
    template: Final = environment.from_string(
        "{{ _('Page not found') }}|{{ moment|date }}|{{ moment|time }}|{{ moment|datetime('short') }}"
        + "|{{ 0.5|percent }}|{{ 1234.5|number }}|{{ texts|localized }}"
        + "|{% trans %}Page not found{% endtrans %}|{{ _('Error %(status_code)s', status_code='<b>') }}",
    )
    with use_language("de"):
        rendered: Final = template.render(moment=_MOMENT, texts={"en": "Pace", "de": "<Tempo>"})
    assert rendered == (
        "Seite nicht gefunden|29.11.2026|00:30|29.11.26, 00:30|50\u00a0%|1.234,5|&lt;Tempo&gt;"
        + "|Seite nicht gefunden|Fehler &lt;b&gt;"
    )
