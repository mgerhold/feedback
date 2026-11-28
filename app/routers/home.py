"""The start page."""

from typing import Annotated
from typing import Optional

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Request
from fastapi.responses import HTMLResponse

from app.models import AdminUser
from app.services.authentication import optional_admin
from app.templating import render

ROUTER = APIRouter()


@ROUTER.get("/", response_class=HTMLResponse, include_in_schema=False)
def index(request: Request, admin: Annotated[Optional[AdminUser], Depends(optional_admin)]) -> HTMLResponse:
    return render(request, "index.html", {"signed_in": admin is not None})
