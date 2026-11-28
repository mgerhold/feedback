import math
from collections import Counter
from typing import Final

import pytest

from app.errors import InvalidPublicToken
from app.services.tokens import TOKEN_ALPHABET
from app.services.tokens import TOKEN_LENGTH
from app.services.tokens import format_public_token
from app.services.tokens import generate_public_token
from app.services.tokens import normalize_public_token
from app.services.tokens import public_event_url
from app.services.tokens import slugify


def test_alphabet_is_crockford_base32() -> None:
    assert len(TOKEN_ALPHABET) == 32
    assert len(set(TOKEN_ALPHABET)) == 32
    assert not set("ilou") & set(TOKEN_ALPHABET)
    assert TOKEN_LENGTH * math.log2(len(TOKEN_ALPHABET)) == 100


def test_generated_tokens_have_the_canonical_form() -> None:
    for _ in range(100):
        token: str = generate_public_token()
        assert len(token) == TOKEN_LENGTH
        assert set(token) <= set(TOKEN_ALPHABET)
        assert normalize_public_token(token) == token


def test_generated_tokens_are_unique_and_use_the_whole_alphabet() -> None:
    tokens: Final = [generate_public_token() for _ in range(2000)]
    assert len(set(tokens)) == len(tokens)
    counts: Final = Counter("".join(tokens))
    assert set(counts) == set(TOKEN_ALPHABET)
    # 40000 characters give 1250 per symbol on average; a biased generator would stand out.
    assert min(counts.values()) > 1000
    assert max(counts.values()) < 1500


def test_format_groups_by_four() -> None:
    assert format_public_token("7km49w3dx8nf2j6rp5tc") == "7km4-9w3d-x8nf-2j6r-p5tc"


@pytest.mark.parametrize(
    "raw",
    [
        "7km4-9w3d-x8nf-2j6r-p5tc",
        "7KM4-9W3D-X8NF-2J6R-P5TC",
        "7km49w3dx8nf2j6rp5tc",
        " 7km4-9w3d-x8nf-2j6r-p5tc ",
    ],
)
def test_normalize_accepts_readable_variants(raw: str) -> None:
    assert normalize_public_token(raw) == "7km49w3dx8nf2j6rp5tc"


def test_normalize_maps_confusable_characters() -> None:
    assert normalize_public_token("OIL0-0000-0000-0000-0000") == "01100000000000000000"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "7km4-9w3d-x8nf-2j6r-p5t",
        "7km4-9w3d-x8nf-2j6r-p5tcc",
        "7km4-9w3d-x8nf-2j6r-p5tu",
        "7km4-9w3d-x8nf-2j6r-p5t!",
        "7km4/9w3d/x8nf/2j6r/p5tc",
        "a" * 1000,
        "7\u212am4-9w3d-x8nf-2j6r-p5tc",
        "７km4-9w3d-x8nf-2j6r-p5tc",
    ],
)
def test_normalize_rejects_invalid_tokens(raw: str) -> None:
    with pytest.raises(InvalidPublicToken):
        _ = normalize_public_token(raw)


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("Rust Embedded Linux", "rust-embedded-linux"),
        ("  C++ & Rust: Grundlagen!  ", "c-rust-grundlagen"),
        ("Übungen für Größen", "uebungen-fuer-groessen"),
        ("Café résumé", "cafe-resume"),
        ("日本語", "event"),
        ("---", "event"),
    ],
)
def test_slugify(title: str, slug: str) -> None:
    assert slugify(title) == slug


def test_slugify_cuts_long_titles_at_a_word_boundary() -> None:
    slug: Final = slugify("advanced " * 20)
    assert len(slug) <= 60
    assert slug.endswith("advanced")
    assert slugify("x" * 100) == "x" * 60


def test_public_event_url() -> None:
    url: Final = public_event_url("https://feedback.example.com/", "rust-embedded-linux", "7km49w3dx8nf2j6rp5tc")
    assert url == "https://feedback.example.com/e/rust-embedded-linux/7km4-9w3d-x8nf-2j6r-p5tc"
