"""The questionnaire builder: pages and actions that edit an ordered element list.

`create_builder_router()` builds the routes for one kind of container (a
questionnaire template, the draft of an event). The caller says below which
URL prefix the routes live and how to find the container for the path
parameter `container_id`; everything else (adding, editing, deleting, moving,
reordering, the library picker, the preview) is the same for every container.
"""

from collections.abc import Callable
from collections.abc import Generator
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from typing import Annotated
from typing import Final
from typing import Optional
from typing import final
from urllib.parse import urlencode

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Path
from fastapi import Query
from fastapi import Request
from fastapi import status
from fastapi.responses import HTMLResponse
from fastapi.responses import JSONResponse
from fastapi.responses import RedirectResponse
from fastapi.responses import Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.context import ClockDep
from app.context import SessionDep
from app.context import SettingsDep
from app.errors import BuilderLocked
from app.errors import ElementNotFound
from app.errors import ElementsLocked
from app.errors import InvalidReorder
from app.errors import QuestionTemplateNotFound
from app.models import QuestionTemplate
from app.schemas.questionnaire import Element
from app.schemas.questionnaire import InformationBlock
from app.schemas.questionnaire import Section
from app.services.authentication import require_admin
from app.services.csrf import verify_csrf
from app.services.element_forms import InformationForm
from app.services.element_forms import SectionForm
from app.services.flash import FlashKind
from app.services.flash import add_flash
from app.services.localization import format_datetime
from app.services.localization import gettext as _
from app.services.localization import ngettext
from app.services.question_forms import QuestionForm
from app.services.question_forms import question_type_from
from app.services.question_library import get_current_question
from app.services.question_library import list_current_questions
from app.services.question_library import question_type_choices
from app.services.question_library import question_type_label
from app.services.question_library import template_search_text
from app.services.question_library import template_text
from app.services.questionnaire_builder import Direction
from app.services.questionnaire_builder import ElementContainer
from app.services.questionnaire_builder import InvalidElements
from app.services.questionnaire_builder import add_element
from app.services.questionnaire_builder import add_questions_from_templates
from app.services.questionnaire_builder import element_summary
from app.services.questionnaire_builder import element_type_label
from app.services.questionnaire_builder import find_element
from app.services.questionnaire_builder import move_element
from app.services.questionnaire_builder import parse_elements
from app.services.questionnaire_builder import referenced_config
from app.services.questionnaire_builder import remove_element
from app.services.questionnaire_builder import reorder_elements
from app.services.questionnaire_builder import replace_element
from app.services.questionnaire_builder import update_elements
from app.templating import render

type ElementId = Annotated[str, Path(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
type BuilderForm = QuestionForm | SectionForm | InformationForm

_SECTION = "section"
_INFORMATION = "information"


@final
@dataclass(frozen=True)
class BuilderTarget:
    """What the builder needs to know about one container.

    `path` is the URL of the builder page; all other builder URLs are below
    it. `page_template` may extend `admin/builder/builder.html` to add
    container settings (block `container_settings`); `context` is passed to it.
    A `locked` target cannot be edited any more: every builder route then shows
    the page that explains why (409), with links to `back_path` and, when
    given, the read-only `snapshot_path`. `updated_at` is when the container was last saved (shown as the
    save status); `preview_back_label` names `back_path` on the preview page when it was not opened from the builder.
    """

    container: ElementContainer
    path: str
    title: str
    back_path: str
    back_label: str
    active_nav: str
    page_template: str = "admin/builder/builder.html"
    locked: bool = False
    snapshot_path: Optional[str] = None
    updated_at: Optional[datetime] = None
    preview_back_label: str = ""
    context: Mapping[str, object] = field(default_factory=dict[str, object])


type BuilderResolver = Callable[[Session, int], Optional[BuilderTarget]]


async def _form_data(request: Request) -> FormData:
    return await request.form()


FormDep = Annotated[FormData, Depends(_form_data)]


def _page(
    request: Request, name: str, target: BuilderTarget, context: dict[str, object], status_code: int = 200
) -> HTMLResponse:
    response: Final = render(
        request,
        name,
        {"active_nav": target.active_nav, "target": target, **target.context, **context},
        status_code=status_code,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def _redirect(
    request: Request,
    settings: SettingsDep,
    target: BuilderTarget,
    message: str,
    kind: FlashKind = "success",
    element_id: Optional[str] = None,
    path: Optional[str] = None,
) -> RedirectResponse:
    base: Final = path or target.path
    location: Final = f"{base}#element-{element_id}" if element_id else base
    response: Final = RedirectResponse(location, status_code=status.HTTP_303_SEE_OTHER)
    add_flash(response, request, settings, kind, message)
    return response


def _report(form: BuilderForm, messages: list[str]) -> None:
    if isinstance(form, QuestionForm):
        form.general_errors.extend(messages)
    else:
        form.errors.extend(messages)


def _blank_form(kind: str) -> Optional[BuilderForm]:
    if kind == _SECTION:
        return SectionForm()
    if kind == _INFORMATION:
        return InformationForm()
    question_type: Final = question_type_from(kind)
    return QuestionForm.blank(question_type) if question_type else None


def _form_from_data(kind: str, data: FormData) -> Optional[BuilderForm]:
    if kind == _SECTION:
        return SectionForm.from_form(data)
    if kind == _INFORMATION:
        return InformationForm.from_form(data)
    question_type: Final = question_type_from(kind)
    return QuestionForm.from_form(question_type, data) if question_type else None


def _form_from_element(element: Element) -> BuilderForm:
    if isinstance(element, Section):
        return SectionForm.from_section(element)
    if isinstance(element, InformationBlock):
        return InformationForm.from_block(element)
    return QuestionForm.from_question(element)


def _kind_of(element: Element) -> str:
    return element.type


def _validated(form: BuilderForm) -> Optional[Element]:
    return form.validate()


def create_builder_router(prefix: str, resolve: BuilderResolver) -> APIRouter:
    """Create the builder routes below `prefix`, which must contain the path parameter `{container_id:int}`.

    `resolve(session, container_id)` returns the `BuilderTarget` or `None`
    (404). When the container cannot be edited any more, `resolve` or the
    container raises `ElementsLocked` (409). Like every administration router, the routes require a signed-in
    administrator and a CSRF token for writes.
    """

    def target_for(session: SessionDep, container_id: int) -> Generator[BuilderTarget]:
        # A container that cannot be changed any more (a locked target, or
        # `ElementsLocked` raised by the container inside the write
        # transaction) gets the explanation page with 409 Conflict.
        target: Final = resolve(session, container_id)
        if target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        try:
            if target.locked:
                raise ElementsLocked(str(container_id))
            yield target
        except ElementsLocked:
            raise BuilderLocked(
                target.title, target.active_nav, target.back_path, target.back_label, target.snapshot_path
            ) from None

    target_dep: Final = Depends(target_for)

    router: Final = APIRouter(
        prefix=prefix,
        dependencies=[Depends(require_admin), Depends(verify_csrf)],
        include_in_schema=False,
    )

    def elements_of(session: SessionDep, target: BuilderTarget) -> list[Element]:
        return parse_elements(target.container.read_elements(session))

    def form_page(
        request: Request,
        target: BuilderTarget,
        kind: str,
        form: BuilderForm,
        action: str,
        element_id: Optional[str] = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        label: Final = (
            _("Section")
            if kind == _SECTION
            else _("Information block")
            if kind == _INFORMATION
            else question_type_label(form.type)
            if isinstance(form, QuestionForm)
            else ""
        )
        return _page(
            request,
            "admin/builder/element_form.html",
            target,
            {"form": form, "kind": kind, "type_label": label, "action": action, "element_id": element_id},
            status_code,
        )

    def stale(request: Request, settings: SettingsDep, target: BuilderTarget) -> RedirectResponse:
        return _redirect(request, settings, target, _("That element does not exist any more."), "warning")

    def invalid(
        request: Request,
        settings: SettingsDep,
        target: BuilderTarget,
        error: InvalidElements,
        path: Optional[str] = None,
    ) -> RedirectResponse:
        return _redirect(request, settings, target, " ".join(error.messages), "error", path=path)

    @router.get("", response_class=HTMLResponse)
    def builder_page(
        request: Request, session: SessionDep, target: Annotated[BuilderTarget, target_dep]
    ) -> HTMLResponse:
        return _page(
            request,
            target.page_template,
            target,
            {
                "elements": elements_of(session, target),
                "element_type_label": element_type_label,
                "element_summary": element_summary,
            },
        )

    @router.get("/preview", response_class=HTMLResponse)
    def preview(
        request: Request,
        session: SessionDep,
        target: Annotated[BuilderTarget, target_dep],
        origin: Annotated[str, Query(alias="from")] = "",
    ) -> HTMLResponse:
        # Only `from=builder` is known; anything else goes back to where the container is listed.
        from_builder: Final = origin == "builder"
        return _page(
            request,
            "admin/builder/preview.html",
            target,
            {
                "elements": elements_of(session, target),
                "back_path": target.path if from_builder else target.back_path,
                "back_label": _("Back to the builder")
                if from_builder
                else target.preview_back_label or target.back_label,
            },
        )

    @router.get("/add", response_class=HTMLResponse)
    def add_page(
        request: Request, session: SessionDep, target: Annotated[BuilderTarget, target_dep], q: str = "", type: str = ""
    ) -> HTMLResponse:  # noqa: A002
        selected: Final = question_type_from(type)
        added_keys: Final = {
            element.template.key
            for element in elements_of(session, target)
            if not isinstance(element, Section | InformationBlock) and element.template is not None
        }
        shown: Final = {template.key for template in list_current_questions(session, q, selected)}
        return _page(
            request,
            "admin/builder/add.html",
            target,
            {
                # All questions are rendered; the ones outside the server-side filter are hidden, so that the
                # script can filter the whole library while the administrator types.
                "rows": [
                    (template, template_text(template), template.key in shown)
                    for template in list_current_questions(session)
                ],
                "search": q.strip(),
                "selected_type": selected.value if selected else "",
                "type_choices": question_type_choices(),
                "added_keys": added_keys,
                "nothing_shown": not shown,
                "type_label": question_type_label,
                "search_text": template_search_text,
            },
        )

    @router.post("/add/library")
    def add_from_library(
        request: Request,
        session: SessionDep,
        clock: ClockDep,
        settings: SettingsDep,
        target: Annotated[BuilderTarget, target_dep],
        data: FormDep,
    ) -> Response:
        # One or more `key` values: the single "Add" buttons and "Add selected" share this route.
        keys: Final[list[str]] = []
        for value in data.getlist("key"):
            if isinstance(value, str) and value not in keys:
                keys.append(value)
        # Stay on the add page, with the search the administrator had.
        search: Final = data.get("q")
        selected: Final = question_type_from(str(data.get("type") or ""))
        params: Final = {
            **({"q": search} if isinstance(search, str) and search.strip() else {}),
            **({"type": selected.value} if selected else {}),
        }
        add_path: Final = f"{target.path}/add" + (f"?{urlencode(params)}" if params else "")
        # Without script the redirect returns to the row that was added (the first one for "Add selected").
        row_path: Final = f"{add_path}#lib-{keys[0]}" if keys else add_path
        wants_json: Final = "application/json" in request.headers.get("accept", "")

        def failure(message: str, code: int) -> Response:
            if wants_json:
                return JSONResponse({"ok": False, "message": message}, status_code=code)
            return _redirect(request, settings, target, message, "warning" if code < 500 else "error", path=add_path)

        if not keys:
            return failure(_("Select at least one question."), status.HTTP_422_UNPROCESSABLE_CONTENT)

        def add_current_versions(elements: list[Element]) -> list[Element]:
            # Read inside the write transaction, so a concurrent delete cannot slip in between.
            templates: Final[list[QuestionTemplate]] = []
            for key in keys:
                template = get_current_question(session, key)
                if template is None:
                    raise QuestionTemplateNotFound(key)
                templates.append(template)
            return add_questions_from_templates(elements, templates)

        try:
            saved = update_elements(session, clock, target.container, add_current_versions)
        except QuestionTemplateNotFound:
            if wants_json:
                return JSONResponse(
                    {"ok": False, "message": _("That question does not exist any more.")},
                    status_code=status.HTTP_404_NOT_FOUND,
                )
            raise HTTPException(status.HTTP_404_NOT_FOUND) from None
        except InvalidElements as error:
            if wants_json:
                return JSONResponse(
                    {"ok": False, "message": " ".join(error.messages)},
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                )
            return invalid(request, settings, target, error, row_path)
        message: Final = ngettext(
            "%(count)d question was added and saved.", "%(count)d questions were added and saved.", len(keys)
        ) % {"count": len(keys)}
        if wants_json:
            return JSONResponse({
                "ok": True,
                "added": len(keys),
                "keys": sorted({
                    element.template.key
                    for element in saved
                    if not isinstance(element, Section | InformationBlock) and element.template is not None
                }),
                "saved_at": format_datetime(clock.now(), settings.timezone),
                "message": message,
            })
        return _redirect(request, settings, target, message, path=row_path)

    @router.get("/new/{kind}", response_class=HTMLResponse)
    def new_element_form(request: Request, target: Annotated[BuilderTarget, target_dep], kind: str) -> HTMLResponse:
        form: Final = _blank_form(kind)
        if form is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        return form_page(request, target, kind, form, f"{target.path}/new/{kind}")

    @router.post("/new/{kind}", response_class=HTMLResponse)
    def create_element(
        request: Request,
        session: SessionDep,
        clock: ClockDep,
        settings: SettingsDep,
        target: Annotated[BuilderTarget, target_dep],
        kind: str,
        data: FormDep,
    ) -> Response:
        form: Final = _form_from_data(kind, data)
        if form is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        action: Final = f"{target.path}/new/{kind}"
        element: Final = _validated(form)
        if element is None:
            return form_page(request, target, kind, form, action, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)
        try:
            saved: Final = update_elements(
                session, clock, target.container, lambda elements: add_element(elements, element)
            )
        except InvalidElements as error:
            _report(form, error.messages)
            return form_page(request, target, kind, form, action, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)
        return _redirect(request, settings, target, _("The element was added and saved."), element_id=saved[-1].id)

    @router.get("/elements/{element_id}/edit", response_class=HTMLResponse)
    def edit_element_form(
        request: Request,
        session: SessionDep,
        settings: SettingsDep,
        target: Annotated[BuilderTarget, target_dep],
        element_id: ElementId,
    ) -> Response:
        try:
            element: Final = find_element(elements_of(session, target), element_id)
        except ElementNotFound:
            return stale(request, settings, target)
        return form_page(
            request,
            target,
            _kind_of(element),
            _form_from_element(element),
            f"{target.path}/elements/{element_id}/edit",
            element_id,
        )

    @router.post("/elements/{element_id}/edit", response_class=HTMLResponse)
    def update_element(
        request: Request,
        session: SessionDep,
        clock: ClockDep,
        settings: SettingsDep,
        target: Annotated[BuilderTarget, target_dep],
        element_id: ElementId,
        data: FormDep,
    ) -> Response:
        try:
            old: Final = find_element(elements_of(session, target), element_id)
        except ElementNotFound:
            return stale(request, settings, target)
        kind: Final = _kind_of(old)
        form: Final = _form_from_data(kind, data)
        if form is None:  # pragma: no cover - stored elements have a known type
            raise HTTPException(status.HTTP_400_BAD_REQUEST)
        action: Final = f"{target.path}/elements/{element_id}/edit"
        element: Final = _validated(form)
        if element is None:
            return form_page(request, target, kind, form, action, element_id, status.HTTP_422_UNPROCESSABLE_CONTENT)
        library_config: Final = referenced_config(session, old)
        try:
            _saved = update_elements(
                session,
                clock,
                target.container,
                lambda elements: replace_element(elements, element_id, element, library_config),
            )
        except ElementNotFound:
            return stale(request, settings, target)
        except InvalidElements as error:
            _report(form, error.messages)
            return form_page(request, target, kind, form, action, element_id, status.HTTP_422_UNPROCESSABLE_CONTENT)
        return _redirect(request, settings, target, _("The changes to the element were saved."), element_id=element_id)

    @router.get("/elements/{element_id}/delete", response_class=HTMLResponse)
    def confirm_delete_element(
        request: Request,
        session: SessionDep,
        settings: SettingsDep,
        target: Annotated[BuilderTarget, target_dep],
        element_id: ElementId,
    ) -> Response:
        try:
            element: Final = find_element(elements_of(session, target), element_id)
        except ElementNotFound:
            return stale(request, settings, target)
        return _page(
            request,
            "admin/builder/delete.html",
            target,
            {
                "element": element,
                "element_type_label": element_type_label,
                "element_summary": element_summary,
            },
        )

    @router.post("/elements/{element_id}/delete")
    def delete_element(
        request: Request,
        session: SessionDep,
        clock: ClockDep,
        settings: SettingsDep,
        target: Annotated[BuilderTarget, target_dep],
        element_id: ElementId,
    ) -> Response:
        try:
            _saved = update_elements(
                session, clock, target.container, lambda elements: remove_element(elements, element_id)
            )
        except ElementNotFound:
            return stale(request, settings, target)
        return _redirect(request, settings, target, _("The element was deleted and the questionnaire was saved."))

    @router.post("/elements/{element_id}/move")
    def move(
        request: Request,
        session: SessionDep,
        clock: ClockDep,
        settings: SettingsDep,
        target: Annotated[BuilderTarget, target_dep],
        element_id: ElementId,
        data: FormDep,
    ) -> Response:
        raw_direction: Final[object] = data.get("direction")
        direction: Direction
        if raw_direction == "up":
            direction = "up"
        elif raw_direction == "down":
            direction = "down"
        else:
            raise HTTPException(status.HTTP_400_BAD_REQUEST)
        try:
            _saved = update_elements(
                session,
                clock,
                target.container,
                lambda elements: move_element(elements, element_id, direction),
            )
        except ElementNotFound:
            return stale(request, settings, target)
        response: Final = RedirectResponse(f"{target.path}#element-{element_id}", status_code=status.HTTP_303_SEE_OTHER)
        return response

    @router.post("/reorder")
    def reorder(
        request: Request,
        session: SessionDep,
        clock: ClockDep,
        settings: SettingsDep,
        target: Annotated[BuilderTarget, target_dep],
        data: FormDep,
    ) -> Response:
        order: Final = [value for value in data.getlist("order") if isinstance(value, str)]
        wants_json: Final = "application/json" in request.headers.get("accept", "")
        try:
            _saved = update_elements(
                session, clock, target.container, lambda elements: reorder_elements(elements, order)
            )
        except InvalidReorder:
            if wants_json:
                return JSONResponse({"ok": False}, status_code=status.HTTP_409_CONFLICT)
            return _redirect(
                request,
                settings,
                target,
                _("The questionnaire was changed in the meantime. The order was not saved."),
                "warning",
            )
        if wants_json:
            return JSONResponse({"ok": True, "saved_at": format_datetime(clock.now(), settings.timezone)})
        return _redirect(request, settings, target, _("The new order was saved."))

    return router
