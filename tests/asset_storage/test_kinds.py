from __future__ import annotations

import pytest

from asset_storage import KindSpec, magic


def test_kindspec_accepts_set_and_converts_to_frozenset() -> None:
    k = KindSpec("pdf", {"application/pdf"}, magic.pdf, 1024)
    assert isinstance(k.allowed_content_types, frozenset)


def test_kindspec_rejects_uppercase_name() -> None:
    with pytest.raises(ValueError):
        KindSpec("PDF", frozenset({"application/pdf"}), magic.pdf, 1024)


def test_kindspec_rejects_slash_in_name() -> None:
    with pytest.raises(ValueError):
        KindSpec("pdf/foo", frozenset({"application/pdf"}), magic.pdf, 1024)


def test_kindspec_rejects_zero_max_bytes() -> None:
    with pytest.raises(ValueError):
        KindSpec("pdf", frozenset({"application/pdf"}), magic.pdf, 0)


def test_magic_pdf() -> None:
    magic.pdf(b"%PDF-1.4\n")
    with pytest.raises(ValueError):
        magic.pdf(b"not a pdf")


def test_magic_any_image_accepts_png() -> None:
    magic.any_image(b"\x89PNG\r\n\x1a\n")


def test_magic_any_image_rejects_junk() -> None:
    with pytest.raises(ValueError):
        magic.any_image(b"junk")
