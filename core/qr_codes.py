"""QR code rendering (qrcode + Pillow) and camera-frame decoding.

Decoding runs on zxing-cpp when it is installed, which reads QR codes *and*
every 1D symbology the warehouse uses (Code 128, EAN-13, UPC, Code 39…) from a
single pass. Without it the module falls back to OpenCV's QR-only detector, so
QR scanning still works on a machine with a thinner dependency set.

Every dependency is imported lazily: a missing package becomes an explicit
message from the API instead of a stack trace at boot.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

QR_DIR = Path(__file__).resolve().parent.parent / "qr_codes"


# =============================================================================
# GENERATION
# =============================================================================

def generation_available() -> Tuple[bool, str]:
    try:
        import qrcode  # noqa: F401
        from PIL import Image  # noqa: F401
    except ImportError as exc:
        return False, f"QR generation unavailable: {exc}. Run: pip install qrcode pillow"
    return True, ""


def make_qr_png(data: str, scale: int = 8, border: int = 2) -> bytes:
    """Render ``data`` as a PNG byte string.

    Error correction is set to M (~15% recovery), a good compromise for labels
    that get scuffed on a warehouse floor while staying readable by a webcam.
    """
    ok, message = generation_available()
    if not ok:
        raise RuntimeError(message)

    import qrcode
    from qrcode.constants import ERROR_CORRECT_M

    payload = str(data or "").strip()
    if not payload:
        raise ValueError("QR payload is empty")

    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_M,
        box_size=max(1, min(int(scale), 40)),
        border=max(1, min(int(border), 16)),
    )
    qr.add_data(payload)
    qr.make(fit=True)

    image = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def write_qr_files(codes: Sequence[str], out_dir: Optional[Path] = None, scale: int = 10) -> List[Path]:
    """Write one ``<CODE>.png`` per code into ``qr_codes/`` and return the paths."""
    target = Path(out_dir) if out_dir else QR_DIR
    target.mkdir(parents=True, exist_ok=True)

    written: List[Path] = []
    for code in codes:
        clean = str(code or "").strip()
        if not clean:
            continue
        path = target / f"{clean}.png"
        path.write_bytes(make_qr_png(clean, scale=scale))
        written.append(path)
    return written


# =============================================================================
# DECODING (server-side fallback for browsers without BarcodeDetector)
# =============================================================================

def zxing_available() -> bool:
    try:
        import zxingcpp  # noqa: F401
    except ImportError:
        return False
    return True


def decoding_available() -> Tuple[bool, str]:
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
    except ImportError as exc:
        return False, f"Symbol decoding unavailable: {exc}. Run: pip install opencv-python numpy"
    return True, ""


def decoder_engine() -> str:
    """Which backend a decode call will use — reported to the operator UI."""
    if zxing_available():
        return "zxing-cpp"
    return "opencv-qr" if decoding_available()[0] else "none"


def decode_symbols_from_bytes(image_bytes: bytes, one_d: bool = True) -> List[Dict]:
    """Decode every symbol in an encoded image (JPEG/PNG) frame.

    Returns ``[{"value": ..., "format": ...}]``, newest reading first, or an empty
    list when nothing readable is present — an unreadable frame is a normal event
    while the operator lines the label up, not an error.

    ``one_d=False`` restricts the search to QR codes, which is both faster and
    safer when the operator only ever presents QR labels.
    """
    ok, message = decoding_available()
    if not ok:
        raise RuntimeError(message)

    import cv2
    import numpy as np

    if not image_bytes:
        return []

    frame = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        return []

    use_zxing = zxing_available()
    detector = None if use_zxing else cv2.QRCodeDetector()

    for candidate in _decode_candidates(cv2, frame):
        found = _read_zxing(candidate, one_d) if use_zxing else _read_opencv_qr(detector, candidate)
        if found:
            return found
    return []


def decode_qr_from_bytes(image_bytes: bytes) -> List[str]:
    """QR-only convenience wrapper returning bare payload strings."""
    return [s["value"] for s in decode_symbols_from_bytes(image_bytes, one_d=False)]


def _decode_candidates(cv2, frame):
    """Progressively harsher preprocessing passes; stop at the first that reads.

    Ordered cheapest-first, because most frames either read immediately or are
    hopeless: a full pass only runs when the earlier ones came back empty.
    """
    height, width = frame.shape[:2]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    yield frame

    # Local contrast lift — rescues a dim phone screen or a shadowed label far
    # better than a global equalise, which blows out the bright surroundings.
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
    yield cv2.cvtColor(clahe.apply(gray), cv2.COLOR_GRAY2BGR)

    # The operator aims at the reticle, so the symbol is usually centred and
    # small. Cropping to it and upscaling puts real pixels back on the modules.
    cy, cx = height // 2, width // 2
    for half_h, half_w, zoom in ((0.34, 0.34, 3), (0.22, 0.45, 3)):  # square, then wide for 1D
        top, bottom = max(0, cy - int(height * half_h)), min(height, cy + int(height * half_h))
        left, right = max(0, cx - int(width * half_w)), min(width, cx + int(width * half_w))
        roi = frame[top:bottom, left:right]
        if roi.size:
            yield cv2.resize(roi, (roi.shape[1] * zoom, roi.shape[0] * zoom), interpolation=cv2.INTER_CUBIC)

    if max(height, width) < 1600:
        yield cv2.resize(frame, (width * 2, height * 2), interpolation=cv2.INTER_CUBIC)


def frame_sharpness(image_bytes: bytes) -> float:
    """Laplacian variance of a frame — under ~30 means codes cannot be resolved."""
    ok, _ = decoding_available()
    if not ok or not image_bytes:
        return 0.0

    import cv2
    import numpy as np

    frame = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if frame is None:
        return 0.0
    return round(float(cv2.Laplacian(frame, cv2.CV_64F).var()), 1)


def dump_debug_frame(directory: Path, image_bytes: bytes, symbols: List[Dict]) -> Optional[Path]:
    """Persist a received camera frame plus its decode result, for diagnosis.

    Keeps only the most recent 60 frames so a scanning session cannot fill the
    disk. Never raises — diagnostics must not break the scanner.
    """
    try:
        directory.mkdir(parents=True, exist_ok=True)
        existing = sorted(directory.glob("frame_*.jpg"))
        for stale in existing[:-59]:
            stale.unlink(missing_ok=True)
            stale.with_suffix(".txt").unlink(missing_ok=True)

        from datetime import datetime
        stamp = datetime.now().strftime("%H%M%S_%f")
        path = directory / f"frame_{stamp}.jpg"
        path.write_bytes(image_bytes)
        result = ", ".join(f"{s['value']} [{s['format']}]" for s in symbols) or "NO SYMBOL FOUND"
        path.with_suffix(".txt").write_text(f"{len(image_bytes)} bytes\n{result}\n", encoding="utf-8")
        return path
    except Exception:
        return None


def _read_zxing(frame, one_d: bool) -> List[Dict]:
    import zxingcpp

    try:
        formats = None if one_d else zxingcpp.BarcodeFormat.QRCode
        results = zxingcpp.read_barcodes(frame, formats=formats) if formats is not None \
            else zxingcpp.read_barcodes(frame)
    except Exception:
        return []

    symbols = []
    for result in results or []:
        value = str(getattr(result, "text", "") or "").strip()
        if value:
            symbols.append({"value": value, "format": str(getattr(result, "format", "") or "unknown")})
    return symbols


def _read_opencv_qr(detector, frame) -> List[Dict]:
    try:
        ok, decoded, _points, _straight = detector.detectAndDecodeMulti(frame)
        if ok:
            values = [str(v).strip() for v in decoded if str(v).strip()]
            if values:
                return [{"value": v, "format": "QRCode"} for v in values]
    except Exception:
        pass

    try:
        value, _points, _straight = detector.detectAndDecode(frame)
        value = str(value or "").strip()
        if value:
            return [{"value": value, "format": "QRCode"}]
    except Exception:
        pass

    return []
