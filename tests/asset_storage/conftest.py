"""Test-Fixtures und gemeinsame KindSpecs fürs Paket."""

from __future__ import annotations

from pathlib import Path

import pytest

from asset_storage import KindSpec, LocalAssetStorage, magic

# ── Magic-Byte-Fixtures ──────────────────────────────────────────────────

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PDF_BYTES = b"%PDF-1.4\n" + b"%fake\n" * 10
CSV_BYTES = b"a;b;c\n1;2;3\n"


# ── KindSpecs für Tests (wie in reporting_api.asset_kinds) ────────────────────

CSV_RAW = KindSpec(
    name="csv_raw",
    allowed_content_types=frozenset(
        {
            "text/csv",
            "application/csv",
            "text/plain",
            "application/vnd.ms-excel",
        }
    ),
    magic_check=None,
    max_bytes=50 * 1024 * 1024,
)

PDF = KindSpec(
    name="pdf",
    allowed_content_types=frozenset({"application/pdf"}),
    magic_check=magic.pdf,
    max_bytes=20 * 1024 * 1024,
)

IMAGE = KindSpec(
    name="image",
    allowed_content_types=frozenset(
        {
            "image/png",
            "image/jpeg",
            "image/webp",
            "image/gif",
        }
    ),
    magic_check=magic.any_image,
    max_bytes=10 * 1024 * 1024,
)


@pytest.fixture
def store(tmp_path: Path) -> LocalAssetStorage:
    return LocalAssetStorage(tmp_path, url_signing_secret=b"test-secret")
