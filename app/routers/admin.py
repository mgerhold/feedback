"""The administration area. Every route here requires a signed-in administrator and a CSRF token on writes."""

from typing import Final

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Request
from fastapi.responses import HTMLResponse

from app.context import ClockDep
from app.context import SessionDep
from app.services.authentication import ADMIN_HOME_PATH
from app.services.authentication import AdminDep
from app.services.authentication import require_admin
from app.services.csrf import verify_csrf
from app.services.dashboard import load_dashboard
from app.templating import render

# The login check comes first, so that an expired session leads to the login
# page instead of a CSRF error.
ROUTER: Final = APIRouter(dependencies=[Depends(require_admin), Depends(verify_csrf)])


@ROUTER.get(ADMIN_HOME_PATH, response_class=HTMLResponse, include_in_schema=False)
def admin_index(request: Request, admin: AdminDep, session: SessionDep, clock: ClockDep) -> HTMLResponse:
    response: Final = render(request, "admin/index.html", {"admin": admin, "dashboard": load_dashboard(session, clock)})
    response.headers["Cache-Control"] = "no-store"
    return response
