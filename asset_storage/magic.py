"""
Magic-Bytes-Checks für häufige Content-Types.

Jede Funktion nimmt die ersten Bytes eines Uploads und wirft
`ValueError`, wenn die Magic-Bytes nicht passen. Wird von `KindSpec.magic_check`
aufgerufen. Apps können eigene Checks schreiben oder komponieren
(z.B. `any_image`).
"""

from __future__ import annotations


def pdf(data: bytes) -> None:
    if not data.startswith(b"%PDF-"):
        raise ValueError("PDF-Magic-Bytes fehlen")


def png(data: bytes) -> None:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("PNG-Magic-Bytes fehlen")


def jpeg(data: bytes) -> None:
    if not data.startswith(b"\xff\xd8\xff"):
        raise ValueError("JPEG-Magic-Bytes fehlen")


def gif(data: bytes) -> None:
    if not (data.startswith(b"GIF87a") or data.startswith(b"GIF89a")):
        raise ValueError("GIF-Magic-Bytes fehlen")


def webp(data: bytes) -> None:
    if not (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        raise ValueError("WEBP-Magic-Bytes fehlen")


def any_image(data: bytes) -> None:
    """Akzeptiert PNG, JPEG, GIF, WEBP."""
    for check in (png, jpeg, gif, webp):
        try:
            check(data)
            return
        except ValueError:
            continue
    raise ValueError("Bild-Format nicht erkannt (erlaubt: PNG/JPEG/GIF/WEBP)")
