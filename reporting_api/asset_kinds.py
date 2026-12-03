"""
Asset-Typen des Reportings. Das Paket `asset_storage` kennt keine
festen Typen — jede App pflegt ihre eigene Registry.

Ergänzungen (neuer Typ, anderes Limit) passieren hier.
"""

from __future__ import annotations

from asset_storage import KindSpec, magic

_MB = 1024 * 1024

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
    max_bytes=50 * _MB,
)

PDF = KindSpec(
    name="pdf",
    allowed_content_types=frozenset({"application/pdf"}),
    magic_check=magic.pdf,
    max_bytes=20 * _MB,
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
    max_bytes=10 * _MB,
)

BY_NAME = {k.name: k for k in (CSV_RAW, PDF, IMAGE)}
