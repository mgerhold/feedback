"""The start page."""

from typing import Final

from fastapi import APIRouter
from fastapi import Request
from fastapi.responses import HTMLResponse

from app.templating import render

ROUTER: Final = APIRouter()


@ROUTER.get("/", response_class=HTMLResponse, include_in_schema=False)
def index(request: Request) -> HTMLResponse:
    return render(request, "index.html")
