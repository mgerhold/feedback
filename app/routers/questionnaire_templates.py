"""Administration of questionnaire templates; the builder for their elements is shared with other containers."""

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
from starlette.datastructures import FormData

from app.context import ClockDep
from app.context import SessionDep
from app.context import SettingsDep
from app.errors import BuiltinQuestionnaireTemplate
from app.errors import InvalidQuestionnaireTitle
from app.errors import QuestionnaireTemplateInUse
from app.errors import QuestionnaireTemplateNotFound
from app.models import QuestionnaireTemplate
from app.routers.questionnaire_builder import BuilderTarget
from app.routers.questionnaire_builder import create_builder_router
from app.services.authentication import require_admin
from app.services.csrf import verify_csrf
from app.services.flash import FlashKind
from app.services.flash import add_flash
from app.services.localization import gettext as _
from app.services.questionnaire_templates import TemplateElements
from app.services.questionnaire_templates import create_template
from app.services.questionnaire_templates import delete_template
from app.services.questionnaire_templates import duplicate_template
from app.services.questionnaire_templates import event_counts
from app.services.questionnaire_templates import get_template
from app.services.questionnaire_templates import list_templates
from app.services.questionnaire_templates import rename_template
from app.services.questionnaire_templates import template_title
from app.templating import render

# The login check comes first, so that an expired session leads to the login
# page instead of a CSRF error.
ROUTER = APIRouter(
    prefix="/admin/templates",
    dependencies=[Depends(require_admin), Depends(verify_csrf)],
    include_in_schema=False,
)

TEMPLATES_PATH = "/admin/templates"


async def _form_data(request: Request) -> FormData:
    return await request.form()


FormDep = Annotated[FormData, Depends(_form_data)]


def _text(data: FormData, name: str) -> str:
    value: Final[object] = data.get(name)
    return value if isinstance(value, str) else ""


def _page(request: Request, name: str, context: dict[str, object], status_code: int = 200) -> HTMLResponse:
    response: Final = render(request, name, {"active_nav": "templates", **context}, status_code=status_code)
    response.headers["Cache-Control"] = "no-store"
    return response


def _redirect(
    request: Request,
    settings: SettingsDep,
    message: str,
    kind: FlashKind = "success",
    path: str = TEMPLATES_PATH,
) -> RedirectResponse:
    response: Final = RedirectResponse(path, status_code=status.HTTP_303_SEE_OTHER)
    add_flash(response, request, settings, kind, message)
    return response


def _template_or_404(session: SessionDep, template_id: int) -> QuestionnaireTemplate:
    template: Final = get_template(session, template_id)
    if template is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return template


def _resolve_builder(session: Session, template_id: int) -> Optional[BuilderTarget]:
    template: Final = get_template(session, template_id)
    if template is None:
        return None
    return BuilderTarget(
        container=TemplateElements(template.id),
        path=f"{TEMPLATES_PATH}/{template.id}",
        title=template_title(template),
        back_path=TEMPLATES_PATH,
        back_label=_("Questionnaire templates"),
        active_nav="templates",
        updated_at=template.updated_at,
        preview_back_label=_("Back to templates"),
        page_template="admin/templates/edit.html",
        context={"template": template, "title_en": template.title_en or "", "title_de": template.title_de or ""},
    )


@ROUTER.get("", response_class=HTMLResponse)
def template_list(request: Request, session: SessionDep) -> HTMLResponse:
    counts: Final = event_counts(session)
    return _page(
        request,
        "admin/templates/list.html",
        {
            "rows": [
                (template, template_title(template), counts.get(template.id, 0)) for template in list_templates(session)
            ],
        },
    )


@ROUTER.get("/new", response_class=HTMLResponse)
def new_template_form(request: Request) -> HTMLResponse:
    return _page(request, "admin/templates/new.html", {"title_en": "", "title_de": "", "error": None})


@ROUTER.post("/new", response_class=HTMLResponse)
def create_questionnaire_template(
    request: Request,
    session: SessionDep,
    clock: ClockDep,
    settings: SettingsDep,
    data: FormDep,
) -> Response:
    title_en: Final = _text(data, "title_en")
    title_de: Final = _text(data, "title_de")
    try:
        template: Final = create_template(session, clock, title_en, title_de)
    except InvalidQuestionnaireTitle as error:
        return _page(
            request,
            "admin/templates/new.html",
            {"title_en": title_en, "title_de": title_de, "error": str(error)},
            status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return _redirect(
        request,
        settings,
        _("The questionnaire template was created. Add the first elements now."),
        path=f"{TEMPLATES_PATH}/{template.id}",
    )


@ROUTER.post("/{template_id:int}/title")
def rename_questionnaire_template(
    request: Request,
    session: SessionDep,
    clock: ClockDep,
    settings: SettingsDep,
    template_id: int,
    data: FormDep,
) -> Response:
    path: Final = f"{TEMPLATES_PATH}/{template_id}"
    try:
        rename_template(session, clock, template_id, _text(data, "title_en"), _text(data, "title_de"))
    except QuestionnaireTemplateNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    except InvalidQuestionnaireTitle as error:
        return _redirect(request, settings, str(error), "error", path)
    return _redirect(request, settings, _("The title was saved."), path=path)


@ROUTER.post("/{template_id:int}/duplicate")
def duplicate_questionnaire_template(
    request: Request,
    session: SessionDep,
    clock: ClockDep,
    settings: SettingsDep,
    template_id: int,
) -> Response:
    try:
        copy: Final = duplicate_template(session, clock, template_id)
    except QuestionnaireTemplateNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    return _redirect(
        request,
        settings,
        _("The questionnaire template was duplicated. You are now editing the copy."),
        path=f"{TEMPLATES_PATH}/{copy.id}",
    )


@ROUTER.get("/{template_id:int}/delete", response_class=HTMLResponse)
def delete_template_form(request: Request, session: SessionDep, template_id: int) -> HTMLResponse:
    template: Final = _template_or_404(session, template_id)
    if template.is_builtin:
        raise HTTPException(status.HTTP_403_FORBIDDEN)
    return _page(
        request,
        "admin/templates/delete.html",
        {
            "template": template,
            "title": template_title(template),
            "event_count": event_counts(session).get(template.id, 0),
        },
    )


@ROUTER.post("/{template_id:int}/delete")
def delete_questionnaire_template(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    template_id: int,
) -> Response:
    try:
        delete_template(session, template_id)
    except QuestionnaireTemplateNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    except BuiltinQuestionnaireTemplate:
        raise HTTPException(status.HTTP_403_FORBIDDEN) from None
    except QuestionnaireTemplateInUse:
        return _redirect(request, settings, _("This template is used by events and cannot be deleted."), "error")
    return _redirect(request, settings, _("The questionnaire template was deleted."))


# The builder routes: /admin/templates/{container_id}, .../add, .../preview, and so on.
ROUTER.include_router(create_builder_router("/{container_id:int}", _resolve_builder))
