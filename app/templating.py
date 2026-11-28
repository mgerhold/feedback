"""The Jinja2 environment and the rendering of HTML pages."""

from collections.abc import Mapping
from pathlib import Path
from typing import Final
from typing import Optional

from jinja2 import Environment
from jinja2 import FileSystemLoader
from jinja2 import StrictUndefined
from jinja2 import select_autoescape
from starlette.requests import Request
from starlette.responses import HTMLResponse
from starlette.templating import Jinja2Templates

from app.config import Settings
from app.context import get_app_context
from app.services.csrf import install_csrf
from app.services.csrf import set_new_csrf_cookie
from app.services.flash import clear_flashes
from app.services.flash import read_flashes
from app.services.localization import current_language
from app.services.localization import install_i18n

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def create_templates(settings: Settings) -> Jinja2Templates:
    """Create the template renderer. HTML and XML templates are always autoescaped."""
    environment: Final = Environment(
        loader=FileSystemLoader(_TEMPLATES_DIR),
        autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=True),
        undefined=StrictUndefined,
        extensions=["jinja2.ext.i18n"],
        trim_blocks=True,
        lstrip_blocks=True,
    )
    install_i18n(environment, settings.timezone)
    install_csrf(environment)

    def common_context(request: Request) -> dict[str, object]:
        return {
            "app_name": settings.app_name,
            "current_language": current_language,
            "flashes": read_flashes(request, settings),
        }

    return Jinja2Templates(env=environment, context_processors=[common_context])


def render(
    request: Request,
    name: str,
    context: Optional[Mapping[str, object]] = None,
    status_code: int = 200,
) -> HTMLResponse:
    """Render a template of the application into an HTML response. `request` is available in the template.

    A CSRF cookie that the template created for its forms is sent along.
    """
    templates: Final = get_app_context(request).templates
    response: Final = templates.TemplateResponse(request, name, dict(context or {}), status_code=status_code)
    set_new_csrf_cookie(request, response)
    clear_flashes(request, response, get_app_context(request).settings)
    return response


_ERROR_TEMPLATES: Final = {
    404: "errors/404.html",
    413: "errors/413.html",
    429: "errors/429.html",
}


def render_error_page(
    request: Request,
    status_code: int,
    headers: Optional[Mapping[str, str]] = None,
) -> HTMLResponse:
    """Render the error page for an HTTP status code, or a generic one for codes without their own page.

    It goes through `render()`, so the CSRF cookie is sent along as well.
    """
    template: Final = _ERROR_TEMPLATES.get(status_code, "errors/error.html")
    response: Final = render(request, template, {"status_code": status_code}, status_code=status_code)
    if headers:
        response.headers.update(headers)
    return response
