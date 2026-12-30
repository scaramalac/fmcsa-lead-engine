"""The 9-section professional report document. Pure Platypus, in-memory, vector
graphics throughout. Never performs assessments — consumes a server snapshot."""
from __future__ import annotations

import hashlib
import io
import time
from datetime import datetime, timezone

from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_LEFT, TA_CENTER
from reportlab.platypus import (BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer,
                                Table, TableStyle, PageBreak, KeepTogether, Flowable, NextPageTemplate)
from reportlab.lib.colors import Color

from . import theme
from .theme import (NAVY, NAVY_DARK, TEAL, TEAL_LIGHT, BLUE, BLUE_LIGHT, WHITE, INK, SLATE,
                    FOG, LINE, AMBER, RED, GREEN, SEVERITY_COLORS, FONT, FONT_BOLD,
                    PAGE_MARGIN, CONTENT_WIDTH)
from .widgets import gauge, hbar, radar, chip, score_color
from reportlab.pdfbase.pdfmetrics import stringWidth
from .models import findings_from_rows, projections, grade_for

PAGE_W, PAGE_H = letter


def strip_invisible(text) -> str:
    """Remove every invisible/spoofing character class: bidi marks and overrides,
    zero-width characters, C0 control characters. Used for ALL dynamic content —
    paragraph paths (via esc) AND raw canvas paths (domain, metadata)."""
    s = str(text if text is not None else "")
    import re as _re
    return _re.sub(
        r"[\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff\x00-\x08\x0b\x0c\x0e-\x1f]",
        "", s,
    )


def esc(text) -> str:
    """Sanitize all dynamic content flowing into paragraphs."""
    return (strip_invisible(text)
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def styles():
    return {
        "h1": ParagraphStyle("h1", fontName=FONT_BOLD, fontSize=22, leading=27, textColor=NAVY, spaceAfter=10),
        "h2": ParagraphStyle("h2", fontName=FONT_BOLD, fontSize=15, leading=19, textColor=NAVY, spaceBefore=14, spaceAfter=7),
        "h3": ParagraphStyle("h3", fontName=FONT_BOLD, fontSize=11.5, leading=15, textColor=INK, spaceBefore=9, spaceAfter=4),
        "body": ParagraphStyle("body", fontName=FONT, fontSize=9.6, leading=13.6, textColor=INK, spaceAfter=6),
        "small": ParagraphStyle("small", fontName=FONT, fontSize=8.4, leading=11.5, textColor=SLATE, spaceAfter=4),
        "tiny": ParagraphStyle("tiny", fontName=FONT, fontSize=7.4, leading=10, textColor=SLATE),
        "coverTitle": ParagraphStyle("coverTitle", fontName=FONT_BOLD, fontSize=30, leading=36, textColor=WHITE, alignment=TA_LEFT),
        "coverSub": ParagraphStyle("coverSub", fontName=FONT, fontSize=12.5, leading=17, textColor=TEAL_LIGHT, alignment=TA_LEFT),
        "white": ParagraphStyle("white", fontName=FONT, fontSize=9.6, leading=13.6, textColor=WHITE),
        "cta": ParagraphStyle("cta", fontName=FONT_BOLD, fontSize=13, leading=17, textColor=WHITE, alignment=TA_CENTER),
    }


class DrawingFlowable(Flowable):
    """Wrap a reportlab Drawing as a Platypus flowable at natural size."""

    def __init__(self, drawing, width=None, height=None, hAlign="LEFT"):
        super().__init__()
        self.drawing = drawing
        self.width = width or drawing.width
        self.height = height or drawing.height
        self.hAlign = hAlign

    def wrap(self, aw, ah):
        return self.width, self.height

    def draw(self):
        from reportlab.graphics import renderPDF
        renderPDF.draw(self.drawing, self.canv, 0, 0)


class SectionBanner(Flowable):
    """Numbered section banner bar."""

    def __init__(self, number, title, width=CONTENT_WIDTH, dest=None):
        super().__init__()
        self.number = number
        self.title = title
        self.width = width
        self.height = 30
        self.dest = dest

    def wrap(self, aw, ah):
        return self.width, self.height

    def draw(self):
        c = self.canv
        if self.dest:
            c.bookmarkPage(self.dest)
        c.saveState()
        c.setFillColor(NAVY)
        c.roundRect(0, 0, self.width, self.height, 4, fill=1, stroke=0)
        c.setFillColor(TEAL_LIGHT)
        c.circle(17, self.height / 2, 11, fill=1, stroke=0)
        c.setFillColor(NAVY)
        c.setFont(FONT_BOLD, 12)
        c.drawCentredString(17, self.height / 2 - 4, str(self.number))
        c.setFillColor(WHITE)
        c.setFont(FONT_BOLD, 12.5)
        c.drawString(36, self.height / 2 - 4.5, self.title)
        c.restoreState()


TEMPLATES = ("standard", "compact")


def normalize_template(value) -> str:
    name = (str(value or "standard").strip().lower() or "standard")
    if name not in TEMPLATES:
        raise ValueError("unknown template: %s" % name)
    return name


def _footer_header(canv, doc, confidential_text, branding, compact=False):
    """Professional header/footer on every content page: brand, confidential, page number."""
    canv.saveState()
    if doc.page > 1:
        header_h = 22 if compact else 30
        canv.setFillColor(NAVY)
        canv.rect(0, PAGE_H - header_h, PAGE_W, header_h, fill=1, stroke=0)
        canv.setFillColor(WHITE)
        canv.setFont(FONT_BOLD, 7.8 if compact else 8.5)
        rt = branding.get("report_title", "Cybersecurity Assessment Report")
        while len(rt) > 8 and stringWidth(rt + " ", FONT_BOLD, 7.8 if compact else 8.5) > CONTENT_WIDTH - 110:
            rt = rt[:-2]
        canv.drawString(PAGE_MARGIN, PAGE_H - (14 if compact else 19), rt)
        canv.setFont(FONT, 7 if compact else 8)
        canv.drawRightString(PAGE_W - PAGE_MARGIN, PAGE_H - (14 if compact else 19), "CONFIDENTIAL")
    footer_y = 16 if compact else 22
    canv.setFillColor(LINE)
    canv.rect(0, footer_y + 10, PAGE_W, 0.7, fill=1, stroke=0)
    canv.setFillColor(SLATE)
    canv.setFont(FONT, 6.8 if compact else 7.6)
    if compact:
        ct = confidential_text
        while len(ct) > 20 and stringWidth(ct + "  |  p.%d" % doc.page, FONT, 6.8) > CONTENT_WIDTH:
            ct = ct[:-2]
        if ct != confidential_text:
            ct = ct.rstrip(" .") + "..."
        canv.drawString(PAGE_MARGIN, footer_y, ct + "  |  p.%d" % doc.page)
    else:
        ct = confidential_text
        while len(ct) > 20 and stringWidth(ct, FONT, 7.6) > CONTENT_WIDTH - 70:
            ct = ct[:-2]
        if ct != confidential_text:
            ct = ct.rstrip(" .") + "�?�"
        canv.drawString(PAGE_MARGIN, footer_y, ct)
        canv.setFont(FONT, 7.6)
        canv.drawRightString(PAGE_W - PAGE_MARGIN, footer_y, "Page %d" % doc.page)
    canv.restoreState()


def build_report(snapshot: dict, branding: dict | None = None, template: str = "standard") -> bytes:
    """Build the full report PDF in memory. `snapshot` is the server-side assessment
    record — the only data source. Returns raw PDF bytes."""
    template = normalize_template(template)
    compact = template == "compact"
    theme.register_fonts()
    # defense in depth: recompute everything from the rows — never trust a stored score
    from app.fleetscore.pdfreport.models import validate_rows, score_from_rows
    snapshot = dict(snapshot)
    snapshot["rows"] = validate_rows(snapshot.get("rows"))
    snapshot["score"] = score_from_rows(snapshot["rows"])
    snapshot["domain"] = strip_invisible(snapshot.get("domain", ""))[:250]
    # OC-3 finding: operator-configured branding also reaches raw canvas paths —
    # strip the same invisible/control classes centrally; length-capped per field
    branding = {k: strip_invisible(v)[:300] if isinstance(v, str) else v for k, v in (branding or {}).items()}
    # link annotations must never carry non-https schemes — the settings API validates,
    # but env-fallback branding bypasses it; enforce at render time (defense in depth)
    for urlkey in ("booking_url", "score_url", "website"):
        v = branding.get(urlkey)
        if isinstance(v, str) and v.strip() and not v.strip().lower().startswith("https://"):
            branding[urlkey] = ""
    advisor_name = branding.get("advisor_name", "Stan C")
    advisor_title = branding.get("advisor_title", "Cybersecurity Advisor")
    booking_url = (branding.get("booking_url") or "").strip()
    score_url = (branding.get("score_url") or "").strip()
    phone = (branding.get("phone") or "").strip()
    email = (branding.get("email") or "").strip()
    website = (branding.get("website") or "").strip()
    report_title = branding.get("report_title", "Cybersecurity Assessment Report")
    disclaimer = branding.get("disclaimer", "")

    st = styles()
    if compact:
        # tighter spacing for compact variant (same sections, no radar page)
        st["body"] = ParagraphStyle("body_c", parent=st["body"], fontSize=9.0, leading=12.2, spaceAfter=4)
        st["small"] = ParagraphStyle("small_c", parent=st["small"], fontSize=7.8, leading=10.2, spaceAfter=2)
        st["h2"] = ParagraphStyle("h2_c", parent=st["h2"], fontSize=13.5, leading=16, spaceBefore=8, spaceAfter=4)
        st["h3"] = ParagraphStyle("h3_c", parent=st["h3"], fontSize=10.5, leading=13, spaceBefore=5, spaceAfter=2)
    buf = io.BytesIO()
    domain = snapshot["domain"]
    score = float(snapshot.get("score", 0))
    rows = snapshot.get("rows", [])
    generated = snapshot.get("generated_at") or datetime.now(timezone.utc).isoformat(timespec="seconds")
    receipt = snapshot.get("receipt", "")
    report_id = "FSA-" + hashlib.sha256((receipt + domain + generated).encode()).hexdigest()[:10].upper()
    confidential = "CONFIDENTIAL — prepared for the authorized requester of %s" % domain

    findings = findings_from_rows(rows)
    proj = projections(findings, score)
    grade = grade_for(score)

    top_margin = 40 if compact else 48
    bottom_margin = 40 if compact else 48
    frame_h = PAGE_H - 44 - top_margin if not compact else PAGE_H - 36 - top_margin
    doc = BaseDocTemplate(buf, pagesize=letter, leftMargin=PAGE_MARGIN, rightMargin=PAGE_MARGIN,
                          topMargin=top_margin, bottomMargin=bottom_margin, title="%s — %s" % (report_title, domain),
                          author="%s, %s" % (advisor_name, advisor_title),
                          subject="Public email and DNS policy assessment",
                          creator="FleetScore reporting engine 1.0")
    frame = Frame(PAGE_MARGIN, 36 if compact else 44, CONTENT_WIDTH, frame_h, id="main", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    cover_frame = Frame(0, 0, PAGE_W, PAGE_H, id="cover", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)

    def on_page(canv, d):
        _footer_header(canv, d, confidential, branding, compact=compact)

    def on_cover(canv, d):
        pass  # cover paints itself

    doc.addPageTemplates([
        PageTemplate(id="cover", frames=[cover_frame], onPage=on_cover),
        PageTemplate(id="main", frames=[frame], onPage=on_page),
    ])

    story = []
    story.extend(_cover_page(snapshot, score, grade, report_id, generated, report_title, branding))
    story.append(NextPageTemplate("main"))
    story.append(PageBreak())
    story.extend(_executive_summary(st, snapshot, score, grade, findings, report_id))
    story.append(PageBreak())
    story.extend(_scorecard(st, snapshot, score, rows, compact=compact))
    if not compact:
        story.append(PageBreak())
    else:
        story.append(Spacer(1, 6))
    story.extend(_detailed_findings(st, findings))
    story.append(PageBreak())
    story.extend(_industry_impact(st))
    if not compact:
        story.append(PageBreak())
    else:
        story.append(Spacer(1, 6))
    story.extend(_roadmap(st, findings))
    if not compact:
        story.append(PageBreak())
    else:
        story.append(Spacer(1, 6))
    story.extend(_projection_section(st, score, proj))
    story.append(PageBreak())
    story.extend(_methodology(st, snapshot, generated, report_id, disclaimer))
    story.append(PageBreak())
    story.extend(_consultation(st, advisor_name, advisor_title, booking_url, score_url, phone, email, website, branding))

    doc.build(story)
    return buf.getvalue()


# ---------------- SECTION 1 — cover ----------------

def _cover_page(snapshot, score, grade, report_id, generated, report_title, branding):
    """One flowable painting the entire cover — stacked full-page flowables would
    spill onto separate pages."""

    class CoverPage(Flowable):
        def __init__(self):
            super().__init__()
            self.width = PAGE_W
            self.height = PAGE_H

        def wrap(self, aw, ah):
            return PAGE_W, PAGE_H

        def draw(self):
            from reportlab.graphics import renderPDF
            c = self.canv
            c.saveState()
            c.setFillColor(NAVY)
            c.rect(0, 0, PAGE_W, PAGE_H, fill=1, stroke=0)
            c.setFillColor(NAVY_DARK)
            c.rect(0, 0, PAGE_W, PAGE_H * 0.42, fill=1, stroke=0)
            c.setFillColor(TEAL)
            c.rect(0, PAGE_H - 8, PAGE_W, 8, fill=1, stroke=0)
            c.setFillColor(TEAL_LIGHT)
            c.setFont(FONT_BOLD, 11)
            c.drawString(PAGE_MARGIN, PAGE_H - 60, branding.get("brand_line", "Fleet cybersecurity advisory"))
            y = PAGE_H - 150
            c.setFillColor(WHITE)
            from reportlab.pdfbase.pdfmetrics import stringWidth
            tsize = 30
            while tsize > 16 and stringWidth(report_title, FONT_BOLD, tsize) > PAGE_W - 2 * PAGE_MARGIN:
                tsize -= 1
            c.setFont(FONT_BOLD, tsize)
            c.drawString(PAGE_MARGIN, y, report_title)
            c.setFont(FONT, 13)
            c.setFillColor(TEAL_LIGHT)
            c.drawString(PAGE_MARGIN, y - 24, "Public email and DNS policy assessment — six published signals")
            c.setFillColor(WHITE)
            c.setFont(FONT_BOLD, 15)
            c.drawString(PAGE_MARGIN, y - 78, "Assessed domain")
            from reportlab.pdfbase.pdfmetrics import stringWidth as _sw2
            dsize = 15
            # width limited to the space left of the gauge — the disc is opaque
            while dsize > 9 and _sw2(snapshot["domain"], FONT, dsize) > PAGE_W - 2 * PAGE_MARGIN - 185:
                dsize -= 0.5
            c.setFont(FONT, dsize)
            c.drawString(PAGE_MARGIN, y - 100, snapshot["domain"])
            meta = [
                ("Assessment date", generated[:19].replace("T", " ") + " UTC"),
                ("Report ID", report_id),
                ("Methodology", "FleetScore v2.0 — public policy indicators"),
                ("Coverage", "Domain & DNS, Email — partial; four further areas unassessed"),
            ]
            my = y - 140
            for label, val in meta:
                c.setFont(FONT_BOLD, 9.5)
                c.setFillColor(TEAL_LIGHT)
                c.drawString(PAGE_MARGIN, my, label.upper())
                c.setFont(FONT, 10.5)
                c.setFillColor(WHITE)
                c.drawString(PAGE_MARGIN + 150, my, val)
                my -= 22
            g = gauge(score, size=170, label="public policy score", dark_bg=True)
            renderPDF.draw(g, c, PAGE_W - PAGE_MARGIN - 170, PAGE_H - 340)
            c.setFillColor(TEAL_LIGHT)
            c.setFont(FONT_BOLD, 12)
            c.drawRightString(PAGE_W - PAGE_MARGIN - 30, PAGE_H - 370, "Grade " + grade)
            # contents panel in the lower band
            c.setFillColor(TEAL_LIGHT)
            c.setFont(FONT_BOLD, 10)
            c.drawString(PAGE_MARGIN, 300, "INSIDE THIS REPORT")
            toc = [
                "Executive summary — plain-English posture and priorities",
                "Security scorecard — measured indicators and category coverage",
                "Detailed findings — evidence, impact and corrective actions",
                "Transportation industry context — educational risk background",
                "Remediation roadmap — prioritized 90-day action plan",
                "Projected score improvement — illustrative, conditional",
                "Methodology and limitations — scope, evidence, scoring v2.0",
                "Consultation and next steps",
            ]
            ty = 280
            c.setFillColor(Color(1, 1, 1, alpha=0.82))
            c.setFont(FONT, 9.5)
            for i, item in enumerate(toc, 2):
                line = "%d.  %s" % (i, item)
                c.drawString(PAGE_MARGIN + 6, ty, line)
                # clickable internal link over the full line — jumps to the section
                from reportlab.pdfbase.pdfmetrics import stringWidth as _sw
                lw = _sw(line, FONT, 9.5) + 8
                c.linkRect("", "sec%d" % i, (PAGE_MARGIN + 6, ty - 3, PAGE_MARGIN + 6 + lw, ty + 10),
                           relative=0, thickness=0)
                ty -= 19
            c.setFillColor(TEAL_LIGHT)
            c.setFont(FONT_BOLD, 9)
            c.drawString(PAGE_MARGIN, 60, "CONFIDENTIAL")
            c.setFillColor(Color(1, 1, 1, alpha=0.75))
            c.setFont(FONT, 8)
            c.drawString(PAGE_MARGIN, 46, "Prepared for the authorized requester of this domain. Not a comprehensive audit,")
            c.drawString(PAGE_MARGIN, 35, "penetration test, certification or guarantee of security. See Methodology and Limitations.")
            c.restoreState()

    return [CoverPage()]


# ---------------- SECTION 2 — executive summary ----------------

def _exec_card(title, value, note, color):
    class Card(Flowable):
        def __init__(self):
            super().__init__()
            self.width = (CONTENT_WIDTH - 24) / 3
            self.height = 74

        def wrap(self, aw, ah):
            return self.width, self.height

        def draw(self):
            c = self.canv
            c.saveState()
            c.setFillColor(FOG)
            c.roundRect(0, 0, self.width, self.height, 6, fill=1, stroke=0)
            c.setFillColor(color)
            c.rect(0, self.height - 5, self.width, 5, fill=1, stroke=0)
            c.setFillColor(SLATE)
            c.setFont(FONT_BOLD, 7.4)
            c.drawString(10, self.height - 20, title.upper())
            c.setFillColor(INK)
            c.setFont(FONT_BOLD, 19)
            c.drawString(10, self.height - 44, str(value))
            c.setFillColor(SLATE)
            c.setFont(FONT, 7.4)
            c.drawString(10, self.height - 60, note[:52])
            c.restoreState()

    return Card()


def _executive_summary(st, snapshot, score, grade, findings, report_id):
    hero = Table([[DrawingFlowable(gauge(score, size=64, label=""), width=64, height=64),
                   Paragraph('<font size="22"><b>%d</b></font><font size="11"> / 100</font><br/><font size="10" color="#5a6b7d">Grade %s — public policy score</font>' % (int(round(score)), grade), st["body"])]],
                 colWidths=[80, CONTENT_WIDTH - 80])
    hero.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), FONT),("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    out = [SectionBanner(2, "Executive Summary", dest="sec2"), Spacer(1, 10), hero, Spacer(1, 8)]
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for f in findings:
        counts[f["severity"]] = counts.get(f["severity"], 0) + 1
    posture = (
        "strong — most published protections are in place" if score >= 80 else
        "moderate — meaningful published protections exist, with important gaps" if score >= 50 else
        "exposed — key published protections are missing"
    )
    strongest = "none at full credit yet"
    weakest = "no measured indicators"
    rows = snapshot.get("rows", [])
    if rows:
        full = [r["title"] for r in rows if r.get("max") and r.get("value", 0) >= r["max"]]
        zero = [r["title"] for r in rows if r.get("value", 0) == 0]
        if full:
            strongest = ", ".join(full)
        if zero:
            weakest = ", ".join(zero)
    out.append(Paragraph(
        "For <b>%s</b>, the public email and DNS policy posture is <b>%s</b>, scoring "
        "<b>%d of 100</b> (grade %s) across six published signals measured on the assessment date. "
        "This is a measurement of what your domain publicly tells the world about how to handle your email — "
        "it does not test internal systems, and a low score does not mean you have been compromised."
        % (esc(snapshot["domain"]), posture, int(score), grade), st["body"]))
    out.append(Spacer(1, 6))
    row = Table([[_exec_card("Findings", str(len(findings)), "across measured signals", TEAL),
                  _exec_card("High + Critical", str(counts.get("high", 0) + counts.get("critical", 0)), "priority attention", RED if counts.get("high") or counts.get("critical") else GREEN),
                  _exec_card("Recoverable points", str(sum(f["points_recoverable"] for f in findings)), "if all corrections verified", BLUE)]],
                colWidths=[(CONTENT_WIDTH - 24) / 3 + 8] * 3)
    row.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), FONT),("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                             ("RIGHTPADDING", (0, 0), (-1, -1), 4)]))
    out.append(row)
    out.append(Spacer(1, 10))
    out.append(Paragraph("<b>Strongest assessed areas:</b> %s." % esc(strongest), st["body"]))
    out.append(Paragraph("<b>Weakest assessed areas:</b> %s." % esc(weakest), st["body"]))
    if findings:
        out.append(Paragraph("Three highest-priority improvements", st["h3"]))
        for f in findings[:3]:
            out.append(Paragraph("<b>%s — %s</b> (%s, %s). %s"
                                 % (f["id"], esc(f["title"]), f["severity"].upper(), esc(f["timeline"]), esc(f["action"])), st["body"]))
    out.append(Paragraph(
        "<b>Operational implications.</b> Gaps in published email policy are most often exploited in this industry "
        "through fraudulent payment instructions, impersonated dispatch communication and invoice redirection — "
        "see Section 5 for educational context. These are industry risks, not observations about your company.", st["body"]))
    out.append(Paragraph(
        "<b>Recommended next steps.</b> Review the prioritized roadmap in Section 6 with the responsible owner, "
        "implement the 0–7 day items first, and use the verification criteria in Section 4 to confirm each correction. "
        "A free 15-minute consultation can walk through this report — details on the final page.", st["body"]))
    out.append(Paragraph(
        "<b>Assessment limitations.</b> Six published signals, one point in time, public DNS only. Website security, "
        "brand protection, infrastructure and compliance are not assessed by this report. See Section 8.", st["small"]))
    return out


# ---------------- SECTION 3 — scorecard ----------------

def _scorecard(st, snapshot, score, rows, compact=False):
    out = [SectionBanner(3, "Security Scorecard", dest="sec3"), Spacer(1, 10)]
    out.append(Paragraph(
        "The six indicators below are the complete measured basis of this report. They roll up into two of the six "
        "reference categories — Domain &amp; DNS and Email Security — which are therefore <b>partially</b> addressed. "
        "Web Security, Brand Protection, Infrastructure and Compliance Signals are <b>not assessed</b> here and are "
        "intentionally shown without scores: absence of evidence is never a grade.", st["body"]))
    out.append(Spacer(1, 8))

    table_rows = [[Paragraph("<b>Indicator</b>", st["small"]), Paragraph("<b>Status</b>", st["small"]),
                   Paragraph("<b>Points</b>", st["small"]), ""]]
    for r in rows:
        maximum = r.get("max", 0)
        value = r.get("value", 0)
        bar = DrawingFlowable(hbar(value, maximum, 150), width=150, height=10)
        frac = value / maximum if maximum else 0
        stat = esc(r.get("status", ""))
        table_rows.append([Paragraph("<b>%s</b>" % esc(r.get("title", "")), st["body"]),
                           Paragraph(stat, st["small"]),
                           Paragraph("%d / %d" % (value, maximum), st["body"]),
                           bar])
    t = Table(table_rows, colWidths=[104, 180, 66, 154])
    t.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), FONT),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, FOG]),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, NAVY),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    out.append(t)
    out.append(Spacer(1, 16))

    out.append(Paragraph("Reference category coverage", st["h3"]))
    # Only categories backed by measured evidence get values. Domain & DNS: DNSSEC+CAA (20 pts);
    # Email: DMARC+SPF+MTA-STS+TLSRPT (80 pts). Percentages of their measured scope.
    catdefs = [
        ("Domain & DNS", ["DNSSEC", "Certificate policy"]),
        ("Email Security", ["DMARC", "SPF", "MTA-STS", "TLS reporting"]),
    ]
    catvals = {}
    for cat, keys in catdefs:
        got = sum(r.get("value", 0) for r in rows if r.get("title") in keys)
        poss = sum(r.get("max", 0) for r in rows if r.get("title") in keys)
        catvals[cat] = (got, poss)
    cov_rows = []
    for cat, keys in catdefs:
        got, poss = catvals[cat]
        pct = round(100 * got / poss) if poss else 0
        cov_rows.append([Paragraph("<b>%s</b>" % cat, st["body"]),
                         Paragraph("partially assessed — %d%% of measured scope" % pct, st["small"]),
                         Paragraph("%d / %d pts" % (got, poss), st["small"])])
    for cat in ("Web Security", "Brand Protection", "Infrastructure", "Compliance Signals"):
        cov_rows.append([Paragraph(cat, st["body"]),
                         Paragraph("not assessed by this report", st["small"]),
                         Paragraph("—", st["small"])])
    t2 = Table(cov_rows, colWidths=[130, 290, 90])
    t2.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), FONT),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 0), (-1, -1), [FOG, WHITE]),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    out.append(t2)
    out.append(Spacer(1, 4 if compact else 6))
    if not compact:
        out.append(Paragraph(
            "Where header-security evidence from an authorized scan exists, the Fleet Header Scoring component contributes "
            "to Web Security in future editions; none was part of this assessment. Category radar is rendered only when at "
            "least three categories carry measured evidence - with two partially-covered categories, it is omitted rather "
            "than drawn misleadingly.", st["small"]))
    return out


# ---------------- SECTION 4 — detailed findings ----------------

def _detailed_findings(st, findings):
    out = [SectionBanner(4, "Detailed Findings", dest="sec4"), Spacer(1, 10)]
    if not findings:
        out.append(Paragraph(
            "No findings: every measured indicator is at full credit. This reflects published policy signals only — "
            "it is not a statement that the organization is secure in general. See Sections 5 and 8.", st["body"]))
        return out
    out.append(Paragraph(
        "%d findings, ordered by priority. Each cites its measured evidence — nothing here is inferred or assumed."
        % len(findings), st["body"]))
    for f in findings:
        block = []
        header = Table([[chip(f["severity"].upper(), SEVERITY_COLORS.get(f["severity"], SLATE)),
                         Paragraph("<b>%s — %s</b>" % (f["id"], esc(f["title"])), st["h3"])]],
                       colWidths=[70, CONTENT_WIDTH - 70])
        header.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), FONT),("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
        block.append(header)
        meta = Table([[Paragraph("<b>Category:</b> %s" % esc(f["category"]), st["small"]),
                       Paragraph("<b>Suggested owner:</b> %s" % esc(f["owner"]), st["small"]),
                       Paragraph("<b>Effort:</b> %s" % esc(f["effort"]), st["small"]),
                       Paragraph("<b>Timeline:</b> %s" % esc(f["timeline"]), st["small"])]],
                     colWidths=[120, 170, 120, CONTENT_WIDTH - 410])
        meta.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), FONT),("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 2),
                                  ("BOTTOMPADDING", (0, 0), (-1, -1), 2), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                  ("LINEABOVE", (0, 0), (-1, 0), 0.5, LINE),
                                  ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE)]))
        block.append(meta)
        for label, key in (("Evidence", "evidence"), ("Business impact", "impact"),
                           ("Technical explanation", "technical"), ("Recommended corrective action", "action"),
                           ("Verification criteria", "verification")):
            block.append(Paragraph("<b>%s.</b> %s" % (label, esc(f[key])), st["body"]))
        block.append(Spacer(1, 10))
        out.append(KeepTogether(block))
    return out


# ---------------- SECTION 5 — industry impact ----------------

INDUSTRY_ITEMS = [
    ("Business email compromise", "Criminals use a convincing look-alike or hijacked mailbox to redirect payments or instructions. Published DMARC/SPF policy is the first line of community defense — it tells everyone else's mail system what to trust."),
    ("Fraudulent payment instructions", "A carrier receives updated banking details that appear to come from a known broker or factor. Verification by phone on a known number is the control; strong domain policy reduces how convincing the fake looks."),
    ("Invoice and factoring fraud", "Forged invoices and redirected factoring payments exploit weak email authentication. The losses are immediate and hard to recover."),
    ("Carrier impersonation", "Impersonators book loads in your name, damaging shipper relationships and inviting double-brokered freight exposure."),
    ("Dispatch interruption", "If dispatch email stops or can't be trusted, operations degrade within hours — drivers wait, loads slip, customers call."),
    ("Unauthorized email access", "A quiet inbox rule forwarding rate confirmations elsewhere is often only discovered after money moves."),
    ("Customer and driver data exposure", "Rate agreements, driver information and settlement details carry obligations beyond the immediate financial loss."),
    ("TMS operational disruption", "Email is the connective tissue of most TMS workflows; losing trust in it cascades into manual workarounds."),
    ("Ransomware-related downtime", "Industry-wide, the largest operational losses come from multi-day outages. Email-borne entry is the most common starting point."),
]


def _industry_impact(st):
    out = [SectionBanner(5, "Transportation Industry Context", dest="sec5"), Spacer(1, 10)]
    out.append(Paragraph(
        "Educational context for the findings in this report. <b>These are general industry risks — not observations "
        "about your company.</b> Nothing in this report claims or implies that your organization has been compromised; "
        "this assessment measures published policy signals only.", st["body"]))
    out.append(Spacer(1, 6))
    for title, body in INDUSTRY_ITEMS:
        out.append(KeepTogether([
            Paragraph("<b>%s</b>" % title, st["h3"]),
            Paragraph(body, st["body"]),
        ]))
    return out


# ---------------- SECTION 6 — remediation roadmap ----------------

def _roadmap(st, findings):
    out = [SectionBanner(6, "Remediation Roadmap", dest="sec6"), Spacer(1, 10)]
    buckets = {"0–7 days": [], "8–30 days": [], "31–60 days": [], "61–90 days": []}
    for f in findings:
        buckets.setdefault(f["timeline"], buckets["31–60 days"]).append(f) if f["timeline"] in buckets else buckets["31–60 days"].append(f)
    labels = [("0–7 days", "Immediate priorities"), ("8–30 days", "Short-term improvements"),
              ("31–60 days", "Medium-term improvements"), ("61–90 days", "Longer-term improvements")]
    any_items = False
    for key, label in labels:
        items = buckets.get(key, [])
        out.append(Paragraph("%s — %s" % (label, key), st["h3"]))
        if not items:
            out.append(Paragraph("No items in this window.", st["small"]))
            continue
        any_items = True
        rows = [["", Paragraph("<b>Action</b>", st["tiny"]), Paragraph("<b>Owner</b>", st["tiny"]),
                 Paragraph("<b>Effort</b>", st["tiny"]), Paragraph("<b>Depends</b>", st["tiny"])]]
        for f in items:
            dep = "verified sending inventory" if f["indicator"] in ("DMARC", "SPF") and f["timeline"] != "0–7 days" else "—"
            rows.append(["☐", Paragraph("%s — %s" % (f["id"], esc(f["action"])), st["small"]),
                         Paragraph(esc(f["owner"]), st["small"]), Paragraph(esc(f["effort"]), st["small"]),
                         Paragraph(dep, st["small"])])
        t = Table(rows, colWidths=[18, 268, 92, 78, CONTENT_WIDTH - 456])
        t.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), FONT),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, FOG]),
            ("LINEBELOW", (0, 0), (-1, 0), 0.8, NAVY),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("FONTNAME", (0, 0), (0, -1), FONT),
            ("FONTSIZE", (0, 0), (0, -1), 10),
        ]))
        out.append(t)
        out.append(Spacer(1, 6))
    if not any_items:
        out.append(Paragraph("No remediation items — all measured indicators are at full credit.", st["body"]))
    out.append(Paragraph(
        "Sequencing note: publish SPF before enforcing DMARC — DMARC enforcement depends on knowing your legitimate "
        "senders. Verify each item against the criteria in Section 4 before marking it complete.", st["small"]))
    return out


# ---------------- SECTION 7 — projected improvement ----------------

def _projection_section(st, score, proj):
    out = [SectionBanner(7, "Projected Score Improvement", dest="sec7"), Spacer(1, 10)]
    out.append(Paragraph(
        "<b>Illustrative and conditional.</b> The public policy score is additive and transparent, so the effect of "
        "each corrective action can be calculated exactly <i>if it is fully implemented and verified</i>. "
        "These projections are not guarantees: future scores depend on correct implementation, and no score — "
        "present or future — is a measure of overall security.", st["body"]))
    out.append(Spacer(1, 8))
    if not proj:
        out.append(Paragraph("Current score: %d of 100 — already at the maximum for this measurement scope." % int(score), st["body"]))
        return out
    rows = [[Paragraph("<b>Finding</b>", st["tiny"]), Paragraph("<b>Corrective action earns</b>", st["tiny"]),
             Paragraph("<b>Projected score after</b>", st["tiny"]), ""]]
    for p in proj:
        bar = DrawingFlowable(hbar(p["cumulative_after"], 100, 130, color=BLUE), width=130, height=10)
        rows.append([Paragraph(p["finding_id"], st["small"]),
                     Paragraph("+%d pts" % p["gain"], st["small"]),
                     Paragraph("%d / 100" % p["cumulative_after"], st["small"]), bar])
    t = Table(rows, colWidths=[70, 150, 140, CONTENT_WIDTH - 360])
    t.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), FONT),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, FOG]),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, NAVY),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    out.append(t)
    out.append(Spacer(1, 12))
    final = proj[-1]["cumulative_after"]
    before = DrawingFlowable(hbar(score, 100, 400, height=16, color=score_color(score)), width=400, height=16)
    after = DrawingFlowable(hbar(final, 100, 400, height=16, color=GREEN), width=400, height=16)
    out.append(Paragraph("<b>Before — current measured score: %d</b>" % int(score), st["small"]))
    out.append(before)
    out.append(Spacer(1, 4))
    out.append(Paragraph("<b>After — if every corrective action is implemented and verified: %d (illustrative)</b>" % final, st["small"]))
    out.append(after)
    return out


# ---------------- SECTION 8 — methodology ----------------

def _methodology(st, snapshot, generated, report_id, disclaimer):
    out = [SectionBanner(8, "Methodology and Limitations", dest="sec8"), Spacer(1, 10)]
    items = [
        ("Assessment scope", "Six published email and DNS policy signals for exactly one domain, measured through public DNS at one point in time. No connections to your systems, no credentials, no active testing."),
        ("Evidence sources", "Public DNS responses via a fixed validating public resolver (Google Public DNS over HTTPS), authenticated-data flag for DNSSEC validation."),
        ("Scoring methodology", "FleetScore v2.0: DMARC up to 35 (reject 35, quarantine 30, monitoring 10), SPF up to 25 (hard fail 25, soft fail 20, limited/neutral 10), DNSSEC 10, MTA-STS 10, TLS reporting 10, CAA 10 — maximum 100. Method version 2.0, additive, fully transparent."),
        ("Category weights", "Weights reflect the relative operational impact of impersonation resistance in email-heavy industries; they are a judgment of this methodology, not an industry standard."),
        ("Assessment coverage", "Two of six reference categories partially measured (Domain & DNS, Email Security). Web Security, Brand Protection, Infrastructure and Compliance Signals were not assessed."),
        ("Assessment timestamp", generated),
        ("Report ID", report_id),
    ]
    for label, body in items:
        out.append(Paragraph("<b>%s.</b> %s" % (label, esc(body)), st["body"]))
    out.append(Spacer(1, 8))
    out.append(Paragraph(
        "<b>Limitations.</b> This public assessment does not constitute a comprehensive cybersecurity audit, penetration "
        "test, certification or guarantee of security. Published policies indicate intent; they do not prove correct "
        "internal operation, and their absence does not prove compromise. Scores are point-in-time and can change as "
        "DNS records change. Indeterminate measurements are reported as unavailable rather than scored as absent.", st["body"]))
    if disclaimer:
        out.append(Paragraph(esc(disclaimer), st["small"]))
    return out


# ---------------- SECTION 9 — consultation ----------------

def _consultation(st, advisor_name, advisor_title, booking_url, score_url, phone, email, website, branding):
    out = []
    from app.fleetscore.pdfreport.qr import qr_for_branding
    try:
        qr_drawing = qr_for_branding(branding, size=70)
    except Exception:
        qr_drawing = None  # QR is decorative — never let it fail report generation

    class FinalPaint(Flowable):
        def wrap(self, aw, ah):
            return PAGE_W, PAGE_H

        def draw(self):
            c = self.canv
            c.saveState()
            c.setFillColor(NAVY)
            c.rect(0, 0, PAGE_W, PAGE_H, fill=1, stroke=0)
            c.setFillColor(TEAL)
            c.rect(0, PAGE_H - 8, PAGE_W, 8, fill=1, stroke=0)
            c.restoreState()

    # final page must be on a fresh page with cover-like template; we render content
    # inside the main frame but paint navy behind — simpler: full-bleed flowable in frame
    out.append(NextPageTemplate("main"))

    class FinalContent(Flowable):
        def __init__(self):
            super().__init__()
            self.width = CONTENT_WIDTH
            self.height = PAGE_H - 44 - 48  # exact main-frame height

        def wrap(self, aw, ah):
            return self.width, self.height

        def draw(self):
            from reportlab.graphics import renderPDF
            c = self.canv
            c.bookmarkPage("sec9")
            c.saveState()
            x0 = -PAGE_MARGIN
            y0 = -44
            c.setFillColor(NAVY)
            c.rect(x0, y0, PAGE_W, PAGE_H, fill=1, stroke=0)
            c.setFillColor(TEAL)
            c.rect(x0, y0 + PAGE_H - 8, PAGE_W, 8, fill=1, stroke=0)
            y = self.height - 90
            c.setFillColor(WHITE)
            c.setFont(FONT_BOLD, 26)
            c.drawString(30, y, "Protect Your Fleet.")
            c.drawString(30, y - 34, "Secure Your Business.")
            c.setFillColor(TEAL_LIGHT)
            c.setFont(FONT, 11.5)
            ty = y - 70
            for line in [
                "I represent a cybersecurity team specializing in transportation and",
                "logistics. I can arrange a consultation and provide you with a",
                "customized proposal for protecting your business.",
            ]:
                c.drawString(30, ty, line)
                ty -= 17
            # CTA buttons — clickable link annotations
            by = ty - 40
            if booking_url:
                c.setFillColor(TEAL)
                c.roundRect(30, by, 240, 40, 6, fill=1, stroke=0)
                c.setFillColor(WHITE)
                c.setFont(FONT_BOLD, 12)
                c.drawCentredString(150, by + 14, "Book a Free Consultation")
                c.linkURL(booking_url, (30, by, 270, by + 40), relative=0)
            else:
                c.setFillColor(Color(1, 1, 1, alpha=0.25))
                c.roundRect(30, by, 240, 40, 6, fill=1, stroke=0)
                c.setFillColor(WHITE)
                c.setFont(FONT, 10)
                c.drawCentredString(150, by + 15, "Consultation booking available soon")
            if score_url:
                c.setFillColor(Color(1, 1, 1, alpha=0.12))
                c.roundRect(290, by, 200, 40, 6, fill=1, stroke=0)
                c.setFillColor(WHITE)
                c.setFont(FONT_BOLD, 11)
                c.drawCentredString(390, by + 14, "Review My Security Score")
                c.linkURL(score_url, (290, by, 490, by + 40), relative=0)
            if qr_drawing and booking_url:
                qr_x = 430
                qr_y = by - 90
                renderPDF.draw(drawing=qr_drawing, canvas=c, x=qr_x, y=qr_y, showBoundary=0)
                c.linkURL(booking_url, (qr_x, qr_y, qr_x + 70, qr_y + 70), relative=0)
                c.setFillColor(TEAL_LIGHT)
                c.setFont(FONT, 7.5)
                c.drawCentredString(qr_x + 35, qr_y - 10, "Scan to book")
            # contact block — only lines that are actually configured
            cy = by - 50
            c.setFont(FONT, 10.5)
            c.setFillColor(TEAL_LIGHT)
            drew_any = False
            for val in (phone, email, website):
                if val:
                    c.drawString(30, cy, val)
                    cy -= 18
                    drew_any = True
            sy = 120
            c.setFillColor(WHITE)
            c.setFont(FONT_BOLD, 13)
            c.drawString(30, sy, advisor_name)
            c.setFont(FONT, 10.5)
            c.setFillColor(TEAL_LIGHT)
            c.drawString(30, sy - 17, advisor_title)
            c.restoreState()

    out.append(FinalContent())
    return out
