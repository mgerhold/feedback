"""QR codes for public feedback URLs, generated locally with segno."""

import io
from typing import Final

import segno

# Quality Q (about 25 % recoverable) tolerates dirty or badly lit projections.
_ERROR_LEVEL: Final = "q"
# The specification requires a quiet zone of at least four modules.
QUIET_ZONE_MODULES: Final = 4
_SVG_SCALE: Final = 10
_PNG_SCALE: Final = 16
_DARK: Final = "#000000"
_LIGHT: Final = "#ffffff"


def make_qr(url: str) -> segno.QRCode:
    return segno.make(url, error=_ERROR_LEVEL, micro=False)


def qr_svg(url: str) -> str:
    """Return the QR code as an SVG document: black on an opaque white background, with quiet zone."""
    buffer: Final = io.BytesIO()
    make_qr(url).save(
        buffer,
        kind="svg",
        scale=_SVG_SCALE,
        border=QUIET_ZONE_MODULES,
        dark=_DARK,
        light=_LIGHT,
        xmldecl=True,
        svgns=True,
        nl=False,
    )
    return buffer.getvalue().decode("utf-8")


def qr_png(url: str) -> bytes:
    """Return the QR code as a PNG image: black on white, with quiet zone."""
    buffer: Final = io.BytesIO()
    make_qr(url).save(buffer, kind="png", scale=_PNG_SCALE, border=QUIET_ZONE_MODULES, dark=_DARK, light=_LIGHT)
    return buffer.getvalue()
