from __future__ import annotations

from typing import Any


def _valid_booking_url(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    url = url.strip()
    if not (url.startswith("https://") and len(url) <= 300 and "@" not in url):
        return None
    return url


def make_qr_drawing(url: str, size: float = 70):
    """Return a ReportLab Drawing for a valid https booking URL, else None."""
    safe_url = _valid_booking_url(url)
    if not safe_url:
        return None
    try:
        import segno
        from reportlab.graphics.shapes import Drawing, Rect
        from reportlab.lib import colors
    except Exception:
        return None
    try:
        qr = segno.make(safe_url, micro=False)
        matrix = list(qr.matrix)
    except Exception:
        return None
    if not matrix:
        return None
    modules = len(matrix)
    # ISO quiet zone: 4 modules of margin on every side, required for reliable scanning
    quiet = 4
    scale = size / float(modules + quiet * 2)
    drawing = Drawing(size, size)
    drawing.add(Rect(0, 0, size, size, fillColor=colors.white, strokeColor=None, strokeWidth=0))
    dark = colors.HexColor("#0B1A2B")
    off = quiet * scale
    for ry, row in enumerate(matrix):
        y = size - ((ry + 1) * scale) - off
        for cx, cell in enumerate(row):
            if cell:
                drawing.add(
                    Rect(
                        cx * scale + off,
                        y,
                        scale,
                        scale,
                        fillColor=dark,
                        strokeColor=None,
                        strokeWidth=0,
                    )
                )
    return drawing


def qr_for_branding(branding: dict | None, size: float = 70):
    """Return QR drawing only when qr_enabled is true and booking_url is valid https."""
    if not isinstance(branding, dict):
        return None
    if branding.get("qr_enabled") is not True:
        return None
    return make_qr_drawing(branding.get("booking_url", ""), size=size)
