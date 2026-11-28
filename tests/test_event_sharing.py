import struct
from typing import Final

import pytest
import segno
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import QuestionnaireTemplate
from app.models import TrainingEvent
from app.services.builtin_content import GENERAL_EVALUATION_KEY
from app.services.events import EventDetails
from app.services.events import close_event
from app.services.events import create_event
from app.services.events import publish_event
from app.services.qr_codes import QUIET_ZONE_MODULES
from app.services.qr_codes import make_qr
from app.services.qr_codes import qr_png
from app.services.qr_codes import qr_svg
from app.services.tokens import format_public_token
from app.services.tokens import public_event_url
from tests.helpers import TEST_BASE_URL
from tests.helpers import ManualClock
from tests.helpers import log_in
from tests.helpers import new_admin

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_URL = "https://feedback.example.com/e/rust/7km4-9w3d-x8nf-2j6r-p5tc"


@pytest.fixture(autouse=True)
def _started(client: TestClient) -> None:
    """Start the app (through the client) so that the built-in templates exist."""


@pytest.fixture
def admin_client(client: TestClient, session: Session, clock: ManualClock) -> TestClient:
    _ = new_admin(session, clock)
    _ = log_in(client)
    return client


def _create(session: Session, clock: ManualClock, title: str = "Rust Embedded Linux") -> TrainingEvent:
    template: Final = session.scalars(
        select(QuestionnaireTemplate).where(QuestionnaireTemplate.builtin_key == GENERAL_EVALUATION_KEY),
    ).one()
    return create_event(session, clock, EventDetails(title=title), template.id)


def test_qr_code_content_and_quiet_zone() -> None:
    qr: Final = make_qr(_URL)
    assert qr.error == "Q"
    assert not qr.is_micro
    assert qr.matrix == segno.make(_URL, error="q", micro=False).matrix
    modules: Final = qr.symbol_size(scale=1, border=0)[0]
    png: Final = qr_png(_URL)
    assert png.startswith(_PNG_MAGIC)
    width, height = struct.unpack(">II", png[16:24])
    assert width == height
    assert width % (modules + 2 * QUIET_ZONE_MODULES) == 0
    assert width // (modules + 2 * QUIET_ZONE_MODULES) >= 8
    svg: Final = qr_svg(_URL)
    assert "<svg" in svg
    assert "#fff" in svg.lower()


def test_images_require_login(client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = publish_event(session, clock, _create(session, clock).id)
    for suffix in ("qr.svg", "qr.png", "present"):
        response = client.get(f"/admin/events/{event.id}/{suffix}", follow_redirects=False)
        assert response.status_code in {303, 307, 401}
        assert "/admin/login" in response.headers.get("location", "/admin/login")


def test_draft_and_unknown_events_are_not_found(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    draft: Final = _create(session, clock)
    for suffix in ("qr.svg", "qr.png", "present"):
        assert admin_client.get(f"/admin/events/{draft.id}/{suffix}").status_code == 404
        assert admin_client.get(f"/admin/events/9999/{suffix}").status_code == 404
    assert "qr.png" not in admin_client.get(f"/admin/events/{draft.id}").text


def test_invalid_parameters_show_error_pages(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = _create(session, clock)
    for suffix in ("qr.svg", "qr.png", "present"):
        response = admin_client.get(f"/admin/events/abc/{suffix}")
        assert response.status_code == 404
        assert response.headers["content-type"].startswith("text/html")
    invalid: Final = admin_client.get(f"/admin/events/{event.id}/qr.svg?download=maybe")
    assert invalid.status_code == 400
    assert invalid.headers["content-type"].startswith("text/html")


def test_image_content_types_and_dispositions(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = publish_event(session, clock, _create(session, clock).id)
    base: Final = f"/admin/events/{event.id}"
    svg: Final = admin_client.get(f"{base}/qr.svg")
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert "content-disposition" not in svg.headers
    assert svg.text == qr_svg(public_event_url(TEST_BASE_URL, event.slug, event.public_token))
    svg_download: Final = admin_client.get(f"{base}/qr.svg?download=1")
    assert svg_download.headers["content-disposition"] == f'attachment; filename="feedback-{event.slug}.svg"'
    png: Final = admin_client.get(f"{base}/qr.png")
    assert png.headers["content-type"] == "image/png"
    assert png.content.startswith(_PNG_MAGIC)
    assert "content-disposition" not in png.headers
    png_download: Final = admin_client.get(f"{base}/qr.png?download=1")
    assert png_download.headers["content-disposition"] == f'attachment; filename="feedback-{event.slug}.png"'
    close_event(session, clock, event.id)
    assert admin_client.get(f"{base}/qr.png").status_code == 200


def test_presentation_view_and_detail_links(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = publish_event(session, clock, _create(session, clock, "Rust <Embedded>").id)
    page: Final = admin_client.get(f"/admin/events/{event.id}/present")
    assert page.status_code == 200
    assert "Rust &lt;Embedded&gt;" in page.text
    assert f"{TEST_BASE_URL}/e/{event.slug}/" in page.text
    assert format_public_token(event.public_token) in page.text
    assert f"/admin/events/{event.id}/qr.svg" in page.text
    assert "css/present.css" in page.text
    assert f'href="/admin/events/{event.id}"' in page.text
    assert "data-present-back" in page.text
    assert "js/present.js" in page.text
    assert "admin-header" not in page.text
    assert page.headers["cache-control"] == "no-store"
    detail: Final = admin_client.get(f"/admin/events/{event.id}").text
    for path in ("qr.svg", "qr.png", "present"):
        assert f"/admin/events/{event.id}/{path}" in detail
