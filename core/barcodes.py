"""1D barcode rendering for roll labels.

The tag's own barcode is a Code 128 carrying exactly the same identifier as its
QR code (``LP-0001``), so a handheld laser gun and a phone camera resolve to the
same database row. EAN-13 is offered for the internal-use ``2x`` number range,
which is what a supplier label normally carries.
"""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

SYMBOLOGIES = ("code128", "ean13")

BARCODE_DIR = Path(__file__).resolve().parent.parent / "qr_codes" / "barcodes"

_EAN13_RE = re.compile(r"^\d{13}$")
# Code 128 covers printable ASCII; reject anything a scanner could not reproduce.
_CODE128_RE = re.compile(r"^[\x20-\x7E]{1,48}$")

_WRITER_OPTIONS = {
    "module_height": 14.0,
    "module_width": 0.42,
    "font_size": 11,
    "text_distance": 3.5,
    "quiet_zone": 5.0,
    "background": "white",
    "foreground": "black",
}


def generation_available() -> Tuple[bool, str]:
    try:
        import barcode  # noqa: F401
        from PIL import Image  # noqa: F401
    except ImportError as exc:
        return False, f"Barcode generation unavailable: {exc}. Run: pip install python-barcode pillow"
    return True, ""


def ean13_check_digit(first_twelve: str) -> str:
    """Standard EAN-13 modulo-10 check digit."""
    digits = str(first_twelve or "").strip()
    if not digits.isdigit() or len(digits) != 12:
        raise ValueError("EAN-13 needs exactly 12 leading digits")
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(digits))
    return str((10 - total % 10) % 10)


def is_valid_ean13(value: str) -> bool:
    candidate = str(value or "").strip()
    if not _EAN13_RE.match(candidate):
        return False
    return ean13_check_digit(candidate[:12]) == candidate[12]


def internal_ean13(sequence: int) -> str:
    """Build an internal-use EAN-13 (prefix 20) from a sequence number."""
    body = f"20{int(sequence):010d}"
    return body + ean13_check_digit(body)


def is_printable_payload(value: str) -> bool:
    return bool(_CODE128_RE.match(str(value or "").strip()))


def make_barcode_png(data: str, symbology: str = "code128", scale: float = 1.0,
                     write_text: bool = True) -> bytes:
    """Render ``data`` as a 1D barcode PNG.

    ``write_text=False`` omits the human-readable line, for callers that place
    their own caption and need the bars to fill the image exactly.
    """
    available, message = generation_available()
    if not available:
        raise RuntimeError(message)

    import barcode
    from barcode.writer import ImageWriter

    payload = str(data or "").strip()
    if not payload:
        raise ValueError("Barcode payload is empty")

    kind = str(symbology or "code128").strip().lower()
    if kind not in SYMBOLOGIES:
        raise ValueError(f"Unsupported symbology: {symbology}")

    if kind == "ean13":
        digits = payload
        if len(digits) == 13:
            if not is_valid_ean13(digits):
                raise ValueError(f"Invalid EAN-13 check digit: {digits}")
            digits = digits[:12]
        if not digits.isdigit() or len(digits) != 12:
            raise ValueError("EAN-13 needs 12 or 13 digits")
        symbol = barcode.get("ean13", digits, writer=ImageWriter())
    else:
        if not is_printable_payload(payload):
            raise ValueError("Code 128 payload must be printable ASCII, 48 characters or fewer")
        symbol = barcode.get("code128", payload, writer=ImageWriter())

    factor = max(0.4, min(float(scale or 1.0), 4.0))
    options = dict(_WRITER_OPTIONS)
    options["module_width"] = _WRITER_OPTIONS["module_width"] * factor
    options["module_height"] = _WRITER_OPTIONS["module_height"] * factor
    if not write_text:
        options["write_text"] = False
        options["text_distance"] = 1.0

    buffer = io.BytesIO()
    symbol.write(buffer, options=options)
    return buffer.getvalue()


def write_barcode_files(codes: Sequence[str], out_dir: Optional[Path] = None,
                        symbology: str = "code128", scale: float = 1.5) -> List[Path]:
    """Write one ``<CODE>.png`` barcode per code and return the paths."""
    target = Path(out_dir) if out_dir else BARCODE_DIR
    target.mkdir(parents=True, exist_ok=True)

    written: List[Path] = []
    for code in codes:
        clean = str(code or "").strip()
        if not clean:
            continue
        path = target / f"{clean}.png"
        path.write_bytes(make_barcode_png(clean, symbology=symbology, scale=scale))
        written.append(path)
    return written
