"""Administration of the question library: reusable question templates."""

from typing import Annotated
from typing import Final
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Path
from fastapi import Request
from fastapi import status
from fastapi.responses import HTMLResponse
from fastapi.responses import RedirectResponse
from fastapi.responses import Response
from starlette.datastructures import FormData

from app.context import ClockDep
from app.context import SessionDep
from app.context import SettingsDep
from app.errors import BuiltinQuestionTemplate
from app.errors import QuestionTemplateNotFound
from app.models import QuestionTemplate
from app.services.authentication import require_admin
from app.services.csrf import verify_csrf
from app.services.flash import FlashKind
from app.services.flash import add_flash
from app.services.localization import gettext as _
from app.services.question_forms import QuestionForm
from app.services.question_forms import question_type_from
from app.services.question_library import builtin_keys
from app.services.question_library import create_question
from app.services.question_library import delete_question
from app.services.question_library import get_current_question
from app.services.question_library import list_current_questions
from app.services.question_library import parse_template
from app.services.question_library import question_type_choices
from app.services.question_library import question_type_label
from app.services.question_library import template_text
from app.services.question_library import update_question
from app.templating import render

# The login check comes first, so that an expired session leads to the login
# page instead of a CSRF error.
ROUTER = APIRouter(
    prefix="/admin/questions",
    dependencies=[Depends(require_admin), Depends(verify_csrf)],
    include_in_schema=False,
)

LIBRARY_PATH = "/admin/questions"

type KeyPath = Annotated[str, Path(pattern=r"^[a-z0-9_]{1,64}$")]


async def _form_data(request: Request) -> FormData:
    return await request.form()


FormDep = Annotated[FormData, Depends(_form_data)]


def _page(request: Request, name: str, context: dict[str, object], status_code: int = 200) -> HTMLResponse:
    response: Final = render(request, name, {"active_nav": "questions", **context}, status_code=status_code)
    response.headers["Cache-Control"] = "no-store"
    return response


def _redirect(request: Request, settings: SettingsDep, message: str, kind: FlashKind = "success") -> RedirectResponse:
    response: Final = RedirectResponse(LIBRARY_PATH, status_code=status.HTTP_303_SEE_OTHER)
    add_flash(response, request, settings, kind, message)
    return response


def _current_or_404(session: SessionDep, key: str) -> QuestionTemplate:
    template: Final = get_current_question(session, key)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return template


def _form_page(
    request: Request,
    form: QuestionForm,
    template: Optional[QuestionTemplate] = None,
    status_code: int = 200,
) -> HTMLResponse:
    return _page(
        request,
        "admin/questions/form.html",
        {
            "form": form,
            "template": template,
            "type_label": question_type_label(form.type),
            "action": f"{LIBRARY_PATH}/{template.key}/edit" if template else f"{LIBRARY_PATH}/new",
        },
        status_code,
    )


@ROUTER.get("", response_class=HTMLResponse)
def question_list(request: Request, session: SessionDep, q: str = "", type: str = "") -> HTMLResponse:  # noqa: A002
    selected: Final = question_type_from(type)
    templates: Final = list_current_questions(session, q, selected)
    return _page(
        request,
        "admin/questions/list.html",
        {
            "rows": [(template, template_text(template)) for template in templates],
            "builtin_keys": builtin_keys(session),
            "search": q.strip(),
            "selected_type": selected.value if selected else "",
            "type_choices": question_type_choices(),
            "type_label": question_type_label,
            "filtered": bool(q.strip() or selected),
        },
    )


@ROUTER.get("/new", response_class=HTMLResponse)
def new_question_form(request: Request, type: str = "") -> HTMLResponse:  # noqa: A002
    question_type: Final = question_type_from(type)
    if question_type is None:
        return _page(request, "admin/questions/choose_type.html", {"type_choices": question_type_choices()})
    return _form_page(request, QuestionForm.blank(question_type))


@ROUTER.post("/new", response_class=HTMLResponse)
def create_question_template(
    request: Request,
    session: SessionDep,
    clock: ClockDep,
    settings: SettingsDep,
    data: FormDep,
) -> Response:
    question_type: Final = question_type_from(data.get("type"))
    if question_type is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST)
    form: Final = QuestionForm.from_form(question_type, data)
    question: Final = form.validate()
    if question is None:
        return _form_page(request, form, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)
    _template = create_question(session, clock, question)
    return _redirect(request, settings, _("The question was added to the library."))


@ROUTER.get("/{key}/edit", response_class=HTMLResponse)
def edit_question_form(request: Request, session: SessionDep, key: KeyPath) -> HTMLResponse:
    template: Final = _current_or_404(session, key)
    question: Final = parse_template(template)
    form: Final = QuestionForm.from_question(question) if question else QuestionForm.blank(template.type)
    if question is None:
        form.general_errors.append(_("The stored configuration is not valid. Please enter the question again."))
    return _form_page(request, form, template)


@ROUTER.post("/{key}/edit", response_class=HTMLResponse)
def update_question_template(
    request: Request,
    session: SessionDep,
    clock: ClockDep,
    settings: SettingsDep,
    key: KeyPath,
    data: FormDep,
) -> Response:
    template: Final = _current_or_404(session, key)
    form: Final = QuestionForm.from_form(template.type, data)
    question: Final = form.validate()
    if question is None:
        return _form_page(request, form, template, status.HTTP_422_UNPROCESSABLE_CONTENT)
    try:
        created: Final = update_question(session, clock, key, question)
    except QuestionTemplateNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    if created is None:
        return _redirect(request, settings, _("Nothing was changed, so there is no new version."), "info")
    return _redirect(
        request,
        settings,
        _("The question was saved as version %(version)d.") % {"version": created.version},
    )


@ROUTER.get("/{key}/delete", response_class=HTMLResponse)
def delete_question_form(request: Request, session: SessionDep, key: KeyPath) -> HTMLResponse:
    template: Final = _current_or_404(session, key)
    if key in builtin_keys(session):
        raise HTTPException(status.HTTP_403_FORBIDDEN)
    return _page(request, "admin/questions/delete.html", {"template": template, "text": template_text(template)})


@ROUTER.post("/{key}/delete")
def delete_question_template(request: Request, session: SessionDep, settings: SettingsDep, key: KeyPath) -> Response:
    try:
        delete_question(session, key)
    except QuestionTemplateNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    except BuiltinQuestionTemplate:
        raise HTTPException(status.HTTP_403_FORBIDDEN) from None
    return _redirect(request, settings, _("The question was deleted from the library."))
