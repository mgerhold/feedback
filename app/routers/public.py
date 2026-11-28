"""The public feedback form below `/e/{slug}/{token}`.

Only the token identifies the event; the slug just makes the URL readable,
and a GET with another slug (or another spelling of the token) is redirected
to the canonical URL. An invalid or unknown token and the token of a draft
get the same 404 page, which reveals nothing. A closed event shows a page
that explains that feedback is no longer accepted.

After a successful submission the browser is redirected to a thank-you page
(post/redirect/get), which can be reloaded without sending anything again.
The security middleware rate limits these paths and marks them `no-store`
and `noindex`.
"""

from typing import Annotated
from typing import Final
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from fastapi.responses import HTMLResponse
from fastapi.responses import RedirectResponse
from fastapi.responses import Response
from sqlalchemy.orm import Session
from starlette.datastructures import URL
from starlette.datastructures import FormData

from app.context import ClockDep
from app.context import SessionDep
from app.context import SettingsDep
from app.errors import CsrfTokenInvalid
from app.errors import EventNotFound
from app.errors import FeedbackNotAccepted
from app.models import EventStatus
from app.models import TrainingEvent
from app.schemas.questionnaire import Questionnaire
from app.services.builtin_content import PARTICIPANT_NAME_KEY
from app.services.csrf import verify_csrf
from app.services.events import published_snapshot
from app.services.submissions import CLIENT_SUBMISSION_ID_FIELD
from app.services.submissions import FeedbackForm
from app.services.submissions import error_summary
from app.services.submissions import find_public_event
from app.services.submissions import form_storage_key
from app.services.submissions import is_accepted
from app.services.submissions import is_valid_client_submission_id
from app.services.submissions import new_client_submission_id
from app.services.submissions import parse_feedback_form
from app.services.submissions import submit_feedback
from app.services.tokens import format_public_token
from app.templating import render

# The only state-changing route checks its CSRF token itself (see `_csrf_is_valid`), so that a failure keeps the
# answers. Any other unsafe route added here must use `Depends(verify_csrf)`.
ROUTER = APIRouter(prefix="/e", include_in_schema=False)

_SUBMISSION_PARAMETER = "submission"


async def _form_data(request: Request) -> FormData:
    return await request.form()


FormDep = Annotated[FormData, Depends(_form_data)]


async def _csrf_is_valid(request: Request, settings: SettingsDep) -> bool:
    """Whether the CSRF token is valid. Mobile browsers may drop the session-only CSRF cookie while the form is
    open; the form is then shown again with the answers and a fresh token instead of the generic error page."""
    try:
        await verify_csrf(request, settings)
    except CsrfTokenInvalid:
        return False
    return True


CsrfValidDep = Annotated[bool, Depends(_csrf_is_valid)]


def _canonical_path(event: TrainingEvent) -> str:
    return f"/e/{event.slug}/{format_public_token(event.public_token)}"


def _is_canonical(event: TrainingEvent, slug: str, token: str) -> bool:
    return slug == event.slug and token == format_public_token(event.public_token)


def _event_or_404(session: Session, token: str) -> TrainingEvent:
    """The published or closed event; anything else is the generic 404 page."""
    event: Final = find_public_event(session, token)
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return event


def _snapshot(event: TrainingEvent) -> Questionnaire:
    snapshot: Final = published_snapshot(event)
    if snapshot is None:  # pragma: no cover - published and closed events always have one (check constraint)
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return snapshot


def _closed_page(request: Request, event: TrainingEvent, status_code: int = status.HTTP_200_OK) -> HTMLResponse:
    return render(request, "public/closed.html", {"event": event}, status_code=status_code)


def _form_page(
    request: Request,
    event: TrainingEvent,
    snapshot: Questionnaire,
    form: Optional[FeedbackForm] = None,
    client_submission_id: Optional[str] = None,
    csrf_failed: bool = False,
) -> HTMLResponse:
    submission_id: Final = client_submission_id or (form and form.client_submission_id) or new_client_submission_id()
    return render(
        request,
        "public/feedback_form.html",
        {
            "event": event,
            "elements": snapshot.elements,
            "has_required": any(question.required for question in snapshot.questions),
            "asks_name": any(
                question.template is not None and question.template.key == PARTICIPANT_NAME_KEY
                for question in snapshot.questions
            ),
            "action": _canonical_path(event),
            "client_submission_id": submission_id,
            "client_submission_id_field": CLIENT_SUBMISSION_ID_FIELD,
            "storage_key": form_storage_key(event),
            "values": form.values if form else {},
            "errors": form.errors if form and not csrf_failed else {},
            "general_errors": form.general_errors if form and not csrf_failed else [],
            "error_summary": error_summary(snapshot, form) if form and not csrf_failed else [],
            "csrf_failed": csrf_failed,
        },
        status_code=(
            status.HTTP_403_FORBIDDEN
            if csrf_failed
            else status.HTTP_422_UNPROCESSABLE_CONTENT
            if form
            else status.HTTP_200_OK
        ),
    )


def _thanks_url(event: TrainingEvent, client_submission_id: str) -> str:
    return str(
        URL(f"{_canonical_path(event)}/thanks").include_query_params(**{_SUBMISSION_PARAMETER: client_submission_id})
    )


@ROUTER.get("/{slug}/{token}", response_class=HTMLResponse)
def feedback_form(request: Request, session: SessionDep, slug: str, token: str) -> Response:
    event: Final = _event_or_404(session, token)
    if not _is_canonical(event, slug, token):
        return RedirectResponse(_canonical_path(event), status_code=status.HTTP_301_MOVED_PERMANENTLY)
    if event.status == EventStatus.CLOSED:
        return _closed_page(request, event)
    return _form_page(request, event, _snapshot(event))


@ROUTER.post("/{slug}/{token}", response_class=HTMLResponse)
def submit_feedback_form(
    request: Request,
    session: SessionDep,
    clock: ClockDep,
    settings: SettingsDep,
    data: FormDep,
    csrf_valid: CsrfValidDep,
    slug: str,
    token: str,
) -> Response:
    # A POST is not redirected: the slug and the spelling of the token do not matter for it.
    del slug
    event: Final = _event_or_404(session, token)
    snapshot: Final = _snapshot(event)
    fields: Final = [(name, value) for name, value in data.multi_items() if isinstance(value, str)]
    form: Final = parse_feedback_form(snapshot, fields)
    client_id: Final = form.client_submission_id
    if not csrf_valid:
        # Nothing is stored; the answers come back with a fresh token and a request to send them again.
        if event.status == EventStatus.CLOSED:
            return _closed_page(request, event, status.HTTP_409_CONFLICT)
        return _form_page(request, event, snapshot, form, csrf_failed=True)
    if client_id is not None and is_accepted(session, event.id, client_id):
        # A retry of a request that was accepted already (for example after a lost response).
        return RedirectResponse(_thanks_url(event, client_id), status_code=status.HTTP_303_SEE_OTHER)
    if event.status == EventStatus.CLOSED:
        return _closed_page(request, event, status.HTTP_409_CONFLICT)
    if client_id is None or not form.is_valid:
        return _form_page(request, event, snapshot, form)
    try:
        result: Final = submit_feedback(session, clock, event.id, client_id, form.answers, settings)
    except FeedbackNotAccepted:
        return _closed_page(request, event, status.HTTP_409_CONFLICT)
    except EventNotFound:
        # Deleted while the request was being handled.
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    return RedirectResponse(_thanks_url(event, result.client_submission_id), status_code=status.HTTP_303_SEE_OTHER)


@ROUTER.get("/{slug}/{token}/thanks", response_class=HTMLResponse)
def thanks(request: Request, session: SessionDep, slug: str, token: str) -> Response:
    """The confirmation after a submission. It only reads, so reloading it is safe."""
    event: Final = _event_or_404(session, token)
    submission_id: Final = request.query_params.get(_SUBMISSION_PARAMETER, "")
    if not is_valid_client_submission_id(submission_id) or not is_accepted(session, event.id, submission_id):
        return RedirectResponse(_canonical_path(event), status_code=status.HTTP_303_SEE_OTHER)
    if not _is_canonical(event, slug, token):
        return RedirectResponse(_thanks_url(event, submission_id), status_code=status.HTTP_301_MOVED_PERMANENTLY)
    return render(
        request,
        "public/thanks.html",
        {
            "event": event,
            "client_submission_id": submission_id,
            "storage_key": form_storage_key(event),
        },
    )
