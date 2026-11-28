"""Public access tokens of training events, and the readable slugs of their URLs."""

import re
import secrets
import unicodedata
from typing import Final

from app.errors import InvalidPublicToken

# Crockford Base32 without the letters I, L, O, and U. Each character carries
# 5 bits, so 20 characters carry 100 bits of entropy.
TOKEN_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"  # noqa: S105 (an alphabet, not a password)
TOKEN_LENGTH = 20
_GROUP_SIZE = 4
_SEPARATOR = "-"
# Longer input is rejected before any processing.
_MAX_RAW_TOKEN_LENGTH = 64
# Characters that Crockford decoding reads as another symbol.
_CONFUSABLE_CHARACTERS = str.maketrans({"i": "1", "l": "1", "o": "0"})

_SLUG_MAX_LENGTH = 60
_FALLBACK_SLUG = "event"
_TRANSLITERATIONS = str.maketrans({
    "ä": "ae",
    "ö": "oe",
    "ü": "ue",
    "Ä": "Ae",
    "Ö": "Oe",
    "Ü": "Ue",
    "ß": "ss",
    "ẞ": "SS",
})
_NON_SLUG_CHARACTERS = re.compile(r"[^a-z0-9]+")


def generate_public_token() -> str:
    """Return a new random token in canonical form: 20 lower-case Crockford Base32 characters."""
    return "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(TOKEN_LENGTH))


def format_public_token(token: str) -> str:
    """Return the token in blocks of four separated by hyphens, the form used in URLs."""
    canonical: Final = normalize_public_token(token)
    return _SEPARATOR.join(canonical[i : i + _GROUP_SIZE] for i in range(0, TOKEN_LENGTH, _GROUP_SIZE))


def normalize_public_token(raw: str) -> str:
    """Return the canonical form of a token from a URL, or raise `InvalidPublicToken`.

    The input may use upper or lower case, may contain the hyphens of the
    readable form or not, and may contain characters that Crockford Base32
    reads as digits (`I` and `L` as 1, `O` as 0).
    """
    if len(raw) > _MAX_RAW_TOKEN_LENGTH:
        raise InvalidPublicToken("token is too long")
    # Unicode case mapping would turn, for example, the Kelvin sign into `k`.
    if not raw.isascii():
        raise InvalidPublicToken("token contains non-ASCII characters")
    candidate: Final = raw.strip().lower().replace(_SEPARATOR, "").translate(_CONFUSABLE_CHARACTERS)
    if len(candidate) != TOKEN_LENGTH or any(character not in TOKEN_ALPHABET for character in candidate):
        raise InvalidPublicToken("token does not have the expected format")
    return candidate


def slugify(title: str, max_length: int = _SLUG_MAX_LENGTH) -> str:
    """Return a readable URL part derived from a title, for example `rust-embedded-linux`.

    Umlauts become two letters, other accents are dropped, and anything else
    that is not a letter or digit becomes a hyphen. The result is cut at a
    word boundary when it is too long. A title without any usable character
    gives `event`.
    """
    ascii_text: Final = (
        unicodedata.normalize("NFKD", title.translate(_TRANSLITERATIONS)).encode("ascii", "ignore").decode("ascii")
    )
    slug = _NON_SLUG_CHARACTERS.sub("-", ascii_text.lower()).strip("-")
    if len(slug) > max_length:
        cut: Final = slug[: max_length + 1]
        boundary: Final = cut.rfind("-")
        slug = (cut[:boundary] if boundary > 0 else slug[:max_length]).strip("-")
    return slug or _FALLBACK_SLUG


def public_event_url(public_base_url: str, slug: str, token: str) -> str:
    """Return the public feedback URL of an event, built from the configured base URL."""
    return f"{public_base_url.rstrip('/')}/e/{slug}/{format_public_token(token)}"
