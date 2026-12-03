"""
KindSpec — Apps definieren ihre eigenen Asset-Typen.

Das Paket kennt keine festen Typen (PDF/CSV/…); jede App pflegt eine Registry
mit `KindSpec`-Instanzen, die der Storage-Layer konsumiert.

Beispiel (FinancialReporting):

    from asset_storage import KindSpec, magic

    CSV_RAW = KindSpec(
        name="csv_raw",
        allowed_content_types=frozenset({
            "text/csv", "application/csv", "text/plain",
            "application/vnd.ms-excel",
        }),
        magic_check=None,                 # CSVs haben keine Magic-Bytes
        max_bytes=50 * 1024 * 1024,
    )
    PDF = KindSpec(
        name="pdf",
        allowed_content_types=frozenset({"application/pdf"}),
        magic_check=magic.pdf,
        max_bytes=20 * 1024 * 1024,
    )
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, FrozenSet

# `name` wird Teil des Storage-Keys → gleiche Regeln wie Tenant-ID,
# aber lower-case only (kosmetisch).
_KIND_NAME_RE = re.compile(r"[a-z0-9_]{1,32}")


@dataclass(frozen=True)
class KindSpec:
    name: str
    allowed_content_types: FrozenSet[str]
    magic_check: Callable[[bytes], None] | None
    max_bytes: int

    def __post_init__(self) -> None:
        if not _KIND_NAME_RE.fullmatch(self.name):
            raise ValueError(
                f"Ungültiger KindSpec.name: {self.name!r} (erlaubt: [a-z0-9_]{{1,32}})"
            )
        if self.max_bytes <= 0:
            raise ValueError("max_bytes muss > 0 sein")
        # frozenset erzwingen, falls Aufrufer set/list übergibt
        if not isinstance(self.allowed_content_types, frozenset):
            object.__setattr__(
                self,
                "allowed_content_types",
                frozenset(self.allowed_content_types),
            )
