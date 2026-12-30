"""Vector widgets: circular score gauge, horizontal performance bars, six-category
radar chart, severity chips. All pure vector — printer-friendly, any scale."""
import math

from reportlab.graphics.shapes import Drawing, Circle, Wedge, Rect, String, Line, Polygon, Group
from reportlab.lib.colors import Color

from . import theme


def score_color(score: float) -> Color:
    if score >= 80:
        return theme.GREEN
    if score >= 60:
        return theme.TEAL
    if score >= 40:
        return theme.AMBER
    return theme.RED


def gauge(score: float, size: float = 110, label: str = "", stroke: float = 11, dark_bg: bool = False) -> Drawing:
    """Circular score gauge: ring + arc proportional to score + centered numeric.
    dark_bg: use light text for placement on navy surfaces."""
    d = Drawing(size, size)
    cx = cy = size / 2
    r = size / 2 - stroke
    text_col = theme.WHITE if dark_bg else theme.INK
    label_col = theme.TEAL_LIGHT if dark_bg else theme.SLATE
    ring_col = Color(1, 1, 1, alpha=0.22) if dark_bg else theme.LINE
    d.add(Circle(cx, cy, r, fillColor=None, strokeColor=ring_col, strokeWidth=stroke))
    frac = max(0.0, min(1.0, score / 100.0))
    if frac > 0:
        # Wedge angles: reportlab 0=east counterclockwise. Start at top (90), sweep clockwise.
        extent = 360 * frac
        d.add(Wedge(cx, cy, r, 90 - extent, 90, fillColor=None,
                    strokeColor=score_color(score), strokeWidth=stroke))
    d.add(String(cx, cy - size * 0.02, str(int(round(score))),
                 fontName=theme.FONT_BOLD, fontSize=size * 0.24, fillColor=text_col,
                 textAnchor="middle"))
    if label:
        d.add(String(cx, cy - size * 0.15, label, fontName=theme.FONT, fontSize=size * 0.068,
                     fillColor=label_col, textAnchor="middle"))
    return d


def hbar(value: float, maximum: float, width: float, height: float = 10,
         color: Color = theme.TEAL, back: Color = theme.LINE) -> Drawing:
    """Horizontal performance bar, value of max."""
    d = Drawing(width, height)
    frac = 0.0 if maximum <= 0 else max(0.0, min(1.0, value / maximum))
    d.add(Rect(0, 0, width, height, fillColor=back, strokeColor=None, rx=height / 2, ry=height / 2))
    if frac > 0:
        d.add(Rect(0, 0, max(height, width * frac), height, fillColor=color, strokeColor=None,
                   rx=height / 2, ry=height / 2))
    return d


def radar(values: list, labels: list, size: float = 240, maximum: float = 100.0) -> Drawing:
    """Six-category radar. values 0..maximum. Only called when evidence exists for
    the rendered axes — the caller decides sufficiency; unassessed axes are passed
    as None and drawn as a hollow ring marker instead of a fake zero."""
    d = Drawing(size, size)
    cx = cy = size / 2
    r = size / 2 - 34
    n = len(values)
    for ring in (0.25, 0.5, 0.75, 1.0):
        pts = []
        for i in range(n):
            a = math.pi / 2 - 2 * math.pi * i / n
            pts.extend([cx + r * ring * math.cos(a), cy + r * ring * math.sin(a)])
        pts.extend([pts[0], pts[1]])
        d.add(Polygon(pts, fillColor=None, strokeColor=theme.LINE, strokeWidth=0.7))
    for i in range(n):
        a = math.pi / 2 - 2 * math.pi * i / n
        x, y = cx + r * math.cos(a), cy + r * math.sin(a)
        d.add(Line(cx, cy, x, y, strokeColor=theme.LINE, strokeWidth=0.7))
        lx, ly = cx + (r + 20) * math.cos(a), cy + (r + 14) * math.sin(a)
        anchor = "middle"
        if math.cos(a) > 0.3:
            anchor = "start"
        elif math.cos(a) < -0.3:
            anchor = "end"
        d.add(String(lx, ly - 3, labels[i], fontName=theme.FONT, fontSize=7.2,
                     fillColor=theme.SLATE, textAnchor=anchor))
    measured = [(i, v) for i, v in enumerate(values) if v is not None]
    if len(measured) >= 3:
        pts = []
        for i in range(n):
            v = values[i]
            frac = 0.0 if v is None else max(0.0, min(1.0, v / maximum))
            a = math.pi / 2 - 2 * math.pi * i / n
            pts.extend([cx + r * frac * math.cos(a), cy + r * frac * math.sin(a)])
        pts.extend([pts[0], pts[1]])
        fill = Color(theme.TEAL.red, theme.TEAL.green, theme.TEAL.blue, alpha=0.25)
        d.add(Polygon(pts, fillColor=fill, strokeColor=theme.TEAL, strokeWidth=1.6))
        for i in range(n):
            v = values[i]
            if v is None:
                continue
            frac = max(0.0, min(1.0, v / maximum))
            a = math.pi / 2 - 2 * math.pi * i / n
            d.add(Circle(cx + r * frac * math.cos(a), cy + r * frac * math.sin(a), 2.6,
                         fillColor=theme.TEAL, strokeColor=theme.WHITE, strokeWidth=0.8))
    for i, v in enumerate(values):
        if v is None:
            a = math.pi / 2 - 2 * math.pi * i / n
            x, y = cx + r * 0.02 * math.cos(a), cy + r * 0.02 * math.sin(a)
            d.add(String(cx + r * 0.5 * math.cos(a), cy + r * 0.5 * math.sin(a) - 2, "n/a",
                         fontName=theme.FONT, fontSize=6, fillColor=theme.SLATE, textAnchor="middle"))
    return d


def chip(text: str, color: Color, width: float = 64, height: float = 15) -> Drawing:
    """Color-coded severity chip with accessible text label inside."""
    d = Drawing(width, height)
    d.add(Rect(0, 0, width, height, fillColor=color, strokeColor=None, rx=3, ry=3))
    d.add(String(width / 2, height / 2 - 3.2, text, fontName=theme.FONT_BOLD, fontSize=7.4,
                 fillColor=theme.WHITE, textAnchor="middle"))
    return d
