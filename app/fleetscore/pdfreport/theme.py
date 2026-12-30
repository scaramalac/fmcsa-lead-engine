"""Visual identity: navy/white/teal/blue palette, typography, layout constants.
Branding is configurable — these are the neutral defaults."""
from pathlib import Path

from reportlab.lib.colors import HexColor, white
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

NAVY = HexColor("#123339")
NAVY_DARK = HexColor("#0c2429")
TEAL = HexColor("#0f766e")
TEAL_LIGHT = HexColor("#bfe6df")
BLUE = HexColor("#2563eb")
BLUE_LIGHT = HexColor("#dbeafe")
WHITE = white
INK = HexColor("#16303a")
SLATE = HexColor("#57707a")
FOG = HexColor("#eef4f4")
LINE = HexColor("#d5e2e2")
AMBER = HexColor("#d97706")
RED = HexColor("#dc2626")
GREEN = HexColor("#16a34a")
ORANGE = HexColor("#ea580c")

SEVERITY_COLORS = {
    "critical": RED,
    "high": ORANGE,
    "medium": AMBER,
    "low": BLUE,
    "info": SLATE,
}

FONTS_DIR = Path(__file__).resolve().parent / "fonts"
_FONT_FAMILY_REGISTERED = False


def register_fonts() -> None:
    """Embedded DejaVu Sans (Bitstream Vera license — embedding permitted, license
    bundled in fonts/). Falls back to reportlab's bundled Vera if missing."""
    global _FONT_FAMILY_REGISTERED
    if _FONT_FAMILY_REGISTERED:
        return
    regular = FONTS_DIR / "DejaVuSans.ttf"
    bold = FONTS_DIR / "DejaVuSans-Bold.ttf"
    try:
        pdfmetrics.registerFont(TTFont("DVS", str(regular)))
        pdfmetrics.registerFont(TTFont("DVS-Bold", str(bold)))
        # reportlab emits a /Helvetica reference into every page's font resources as
        # part of its initial graphics state, even when nothing draws with it. Alias the
        # metrics name to the embedded DejaVu face so no unembedded base-14 font can ever
        # appear in output (OC-15 finding) — anything that does fall back also renders DejaVu.
        pdfmetrics.registerFont(TTFont("Helvetica", str(regular)))
        pdfmetrics.registerFont(TTFont("Helvetica-Bold", str(bold)))
    except Exception:
        import reportlab
        base = Path(reportlab.__file__).resolve().parent / "fonts"
        pdfmetrics.registerFont(TTFont("DVS", str(base / "Vera.ttf")))
        pdfmetrics.registerFont(TTFont("DVS-Bold", str(base / "VeraBd.ttf")))
        pdfmetrics.registerFont(TTFont("Helvetica", str(base / "Vera.ttf")))
        pdfmetrics.registerFont(TTFont("Helvetica-Bold", str(base / "VeraBd.ttf")))
    _FONT_FAMILY_REGISTERED = True


FONT = "DVS"
FONT_BOLD = "DVS-Bold"

PAGE_MARGIN = 54
CONTENT_WIDTH = 612 - 2 * PAGE_MARGIN  # US Letter width 612pt
