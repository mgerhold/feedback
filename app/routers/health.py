"""The health check for the container runtime."""

from typing import Final

from fastapi import APIRouter
from fastapi import status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.context import SessionDep

ROUTER: Final = APIRouter()


@ROUTER.get("/healthz", include_in_schema=False)
def healthz(session: SessionDep) -> JSONResponse:
    """Answer 200 when the application runs and can read the database, otherwise 503."""
    try:
        _ = session.execute(text("SELECT 1")).scalar_one()
    except SQLAlchemyError:
        return JSONResponse({"status": "unavailable"}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    return JSONResponse({"status": "ok"})
