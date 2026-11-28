"""The privacy information page."""

import re
from pathlib import Path
from typing import Annotated
from typing import Final
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Request
from fastapi.responses import HTMLResponse

from app.config import Settings
from app.context import SettingsDep
from app.models import AdminUser
from app.services.authentication import optional_admin
from app.services.localization import current_language
from app.templating import render

ROUTER = APIRouter()

_BLANK_LINE_PATTERN = re.compile(r"\n[ \t]*\n")


def privacy_paragraphs(settings: Settings) -> Optional[list[str]]:
    """Return the paragraphs of the operator’s privacy text for the current language, or `None` if none is set.

    The file of the other language is used when the current one has none.
    Paragraphs are separated by blank lines; line breaks inside them are kept.
    """
    english: Final = settings.privacy_text_file_en
    german: Final = settings.privacy_text_file_de
    preferred, other = (german, english) if current_language() == "de" else (english, german)
    path: Final[Optional[Path]] = preferred or other
    if path is None:
        return None
    text: Final = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return [paragraph.strip() for paragraph in _BLANK_LINE_PATTERN.split(text) if paragraph.strip()]


@ROUTER.get("/privacy", response_class=HTMLResponse, include_in_schema=False)
def privacy(
    request: Request,
    settings: SettingsDep,
    admin: Annotated[Optional[AdminUser], Depends(optional_admin)],
) -> HTMLResponse:
    context: Final = {"custom_paragraphs": privacy_paragraphs(settings), "signed_in": admin is not None}
    return render(request, "public/privacy.html", context)
