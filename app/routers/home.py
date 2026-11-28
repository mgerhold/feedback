"""The start page."""

from fastapi import APIRouter
from fastapi import Request
from fastapi.responses import HTMLResponse

from app.templating import render

ROUTER = APIRouter()


@ROUTER.get("/", response_class=HTMLResponse, include_in_schema=False)
def index(request: Request) -> HTMLResponse:
    return render(request, "index.html")
