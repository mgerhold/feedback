import csv
import io
from datetime import timedelta
from typing import Final

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.database import write_transaction
from app.models import FeedbackSubmission
from app.models import JsonObject
from app.models import TrainingEvent
from app.services.events import EventDetails
from app.services.events import close_event
from app.services.events import create_event
from app.services.exports import neutralize_formula
from tests.helpers import ManualClock
from tests.helpers import log_in
from tests.helpers import new_admin
from tests.submission_helpers import published_event


@pytest.fixture(autouse=True)
def _started(client: TestClient) -> None:
    """Start the app (through the client) so that the built-in content exists."""


@pytest.fixture
def admin_client(client: TestClient, session: Session, clock: ManualClock) -> TestClient:
    _ = new_admin(session, clock)
    _ = log_in(client)
    return client


FULL: JsonObject = {
    "rating": {"value": 4, "comment": '=HYPERLINK("http://x")'},
    "pace": {"option": "right"},
    "single": {"not_applicable": True},
    "multi": {"options": ["m1", "m3"], "comment": "Gut"},
    "short": {"text": "+1"},
    "long": {"text": "Zeile 1\nZeile 2 – äöü"},
    "matrix": {"items": {"i1": {"value": 2}, "i2": {"not_applicable": True}}},
}
SPARSE: JsonObject = {
    "rating": {"not_applicable": True},
    "multi": {"not_applicable": True},
    "short": {"text": "@SUM(A1)"},
    "long": {"text": "-2"},
    "matrix": {"items": {"i1": {"value": 3}}},
    "optmatrix": {"items": {"j2": {"value": 0}}},
}


def _add(session: Session, event: TrainingEvent, clock: ManualClock, *answers: JsonObject) -> list[int]:
    ids: Final[list[int]] = []
    with write_transaction(session):
        for index, data in enumerate(answers):
            submission = FeedbackSubmission(
                event_id=event.id,
                client_submission_id=f"client{index:014d}",
                submitted_at=clock.now() + timedelta(minutes=index),
                answers=data,
            )
            session.add(submission)
            session.flush()
            ids.append(submission.id)
    return ids


def _csv_rows(client: TestClient, event_id: int) -> list[list[str]]:
    response: Final = client.get(f"/admin/events/{event_id}/export.csv")
    assert response.status_code == 200
    assert response.content.startswith(b"\xef\xbb\xbf")
    text: Final = response.content.decode("utf-8")
    assert "\r\n" in text
    return list(csv.reader(io.StringIO(text.removeprefix("﻿"))))


def test_exports_require_login(client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    for suffix in ("export.csv", "export.json"):
        response = client.get(f"/admin/events/{event.id}/{suffix}", follow_redirects=False)
        assert response.status_code in {303, 307, 401}
        assert "/admin/login" in response.headers.get("location", "/admin/login")


def test_draft_and_unknown_events_are_not_found(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    draft: Final = create_event(session, clock, EventDetails(title="Draft"))
    for suffix in ("export.csv", "export.json"):
        assert admin_client.get(f"/admin/events/{draft.id}/{suffix}").status_code == 404
        assert admin_client.get(f"/admin/events/999999/{suffix}").status_code == 404
    page: Final = admin_client.get(f"/admin/events/{draft.id}").text
    assert "export.csv" not in page


def test_detail_page_links_to_exports(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    page: Final = admin_client.get(f"/admin/events/{event.id}").text
    assert f"/admin/events/{event.id}/export.csv" in page
    assert f"/admin/events/{event.id}/export.json" in page


def test_json_export(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    ids: Final = _add(session, event, clock, FULL, SPARSE)
    response: Final = admin_client.get(f"/admin/events/{event.id}/export.json")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="feedback-{event.slug}-{clock.now().date().isoformat()}.json"'
    )
    data: Final = response.json()
    assert data["format_version"] == 1
    assert data["event"]["title"] == event.title
    assert data["event"]["status"] == "published"
    assert "public_token" not in data["event"]
    assert "internal_notes" not in data["event"]
    assert event.public_token not in response.text
    assert data["questionnaire"]["schema_version"] == 1
    assert [element["id"] for element in data["questionnaire"]["elements"]][:3] == ["s1", "info", "rating"]
    assert [submission["id"] for submission in data["submissions"]] == ids
    first, second = data["submissions"]
    assert first["submitted_at"].endswith("+00:00")
    assert list(first["answers"]) == ["rating", "pace", "single", "multi", "short", "long", "matrix", "optmatrix"]
    assert first["answers"]["multi"] == {"options": ["m1", "m3"], "comment": "Gut"}
    assert first["answers"]["single"] == {"not_applicable": True}
    assert first["answers"]["optmatrix"] is None
    assert first["answers"]["matrix"]["items"] == {"i1": {"value": 2}, "i2": {"not_applicable": True}}
    assert second["answers"]["pace"] is None
    assert second["answers"]["matrix"]["items"] == {"i1": {"value": 3}, "i2": None}
    assert second["answers"]["long"] == {"text": "-2"}


def test_csv_export(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    ids: Final = _add(session, event, clock, FULL, SPARSE)
    response: Final = admin_client.get(f"/admin/events/{event.id}/export.csv")
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-disposition"].endswith('.csv"')
    header, first, second = _csv_rows(admin_client, event.id)
    columns: Final = [cell[cell.rindex("[") + 1 : -1] for cell in header]
    assert columns == [
        "submission_id",
        "submitted_at",
        "rating",
        "rating.comment",
        "pace",
        "single",
        "multi.m1",
        "multi.m2",
        "multi.m3",
        "multi.comment",
        "short",
        "long",
        "matrix.i1",
        "matrix.i2",
        "optmatrix.j1",
        "optmatrix.j2",
    ]
    assert header[2] == "How satisfied are you? [rating]"
    assert header[6] == "Which topics? – Option m1 [multi.m1]"
    row: Final = dict(zip(columns, first, strict=True))
    assert row["submission_id"] == str(ids[0])
    assert row["rating"] == "4"
    assert row["rating.comment"] == '\'=HYPERLINK("http://x")'
    assert row["pace"] == "right"
    assert row["single"] == "N/A"
    assert [row["multi.m1"], row["multi.m2"], row["multi.m3"]] == ["1", "0", "1"]
    assert row["multi.comment"] == "Gut"
    assert row["short"] == "'+1"
    assert row["long"] == "Zeile 1\nZeile 2 – äöü"
    assert [row["matrix.i1"], row["matrix.i2"]] == ["2", "N/A"]
    assert [row["optmatrix.j1"], row["optmatrix.j2"]] == ["", ""]
    other: Final = dict(zip(columns, second, strict=True))
    assert [other["rating"], other["rating.comment"], other["pace"], other["single"]] == ["N/A", "", "", ""]
    assert [other["multi.m1"], other["multi.m2"], other["multi.m3"]] == ["N/A"] * 3
    assert other["short"] == "'@SUM(A1)"
    assert other["long"] == "'-2"
    assert [other["matrix.i1"], other["matrix.i2"]] == ["3", ""]
    assert [other["optmatrix.j1"], other["optmatrix.j2"]] == ["", "0"]


def test_unreadable_answers_are_exported_without_answers(
    admin_client: TestClient,
    session: Session,
    clock: ManualClock,
) -> None:
    event: Final = published_event(session, clock)
    ids: Final = _add(session, event, clock, {"rating": "not an answer"}, FULL)
    data: Final = admin_client.get(f"/admin/events/{event.id}/export.json").json()
    unreadable, readable = data["submissions"]
    assert unreadable["id"] == ids[0]
    assert unreadable["unreadable"] is True
    assert set(unreadable["answers"]) == set(readable["answers"])
    assert all(answer is None for answer in unreadable["answers"].values())
    assert "unreadable" not in readable
    assert readable["answers"]["rating"]["value"] == 4
    header, first, second = _csv_rows(admin_client, event.id)
    assert first[:2] == [str(ids[0]), unreadable["submitted_at"]]
    assert first[2:] == [""] * (len(header) - 2)
    assert second[2] == "4"


def test_csv_header_follows_language(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    admin_client.cookies.set("language", "de")
    header: Final = _csv_rows(admin_client, event.id)[0]
    assert header[0].endswith("[submission_id]")
    assert header[3].endswith("[rating.comment]")


def test_zero_submissions_and_closed_event(admin_client: TestClient, session: Session, clock: ManualClock) -> None:
    event: Final = published_event(session, clock)
    close_event(session, clock, event.id)
    rows: Final = _csv_rows(admin_client, event.id)
    assert len(rows) == 1
    data: Final = admin_client.get(f"/admin/events/{event.id}/export.json").json()
    assert data["submissions"] == []
    assert data["event"]["status"] == "closed"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("=1+1", "'=1+1"),
        ("+49 123", "'+49 123"),
        ("-x", "'-x"),
        ("@cmd", "'@cmd"),
        ("\tTab", "'\tTab"),
        ("\rCR", "'\rCR"),
        ("＝1", "'＝1"),
        ("Hallo = Welt", "Hallo = Welt"),
        ("", ""),
    ],
)
def test_neutralize_formula(value: str, expected: str) -> None:
    assert neutralize_formula(value) == expected
