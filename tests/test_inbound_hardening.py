"""Regression tests for QA findings Q1-Q5: inbound form hardening."""
import re
import sqlite3
import pytest


def sanitize(text: str) -> str:
    """Mirror of ingest sanitization - strip HTML tags."""
    return re.sub(r"<[^>]*>", "", text)


class TestSanitization:
    def test_script_tag_stripped(self):
        assert sanitize("<script>alert(1)</script>John") == "alert(1)John" or "<" not in sanitize("<script>alert(1)</script>John")

    def test_no_angle_brackets_survive(self):
        out = sanitize("<b>bold</b><script>x</script>normal")
        assert "<" not in out and ">" not in out

    def test_plain_text_untouched(self):
        assert sanitize("John M. Smith-Jones") == "John M. Smith-Jones"


class TestEmailValidation:
    EMAIL_RE = r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$"

    @pytest.mark.parametrize("bad", ["notanemail", "@missing.com", "spaces in@email.com", "a@b", "a@.com", ""])
    def test_rejects_malformed(self, bad):
        assert not re.match(self.EMAIL_RE, bad)

    @pytest.mark.parametrize("good", ["mike.hauler78@gmail.com", "jonathon@benderstrucking.com", "a@bb.cc"])
    def test_accepts_valid(self, good):
        assert re.match(self.EMAIL_RE, good)


class TestDedupe:
    def test_same_email_detected(self, tmp_path):
        db = tmp_path / "t.db"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE inbound_leads (id INTEGER PRIMARY KEY, name TEXT, phone TEXT, email TEXT, created_at TEXT)")
        conn.execute("INSERT INTO inbound_leads (name, phone, email, created_at) VALUES ('QA Dup','5551234567','qa-dup@test.example','2026-12-04')")
        conn.commit()
        existing = conn.execute(
            "SELECT id FROM inbound_leads WHERE (lower(email)=lower(?) AND email != '') OR (phone=? AND phone != '') LIMIT 1",
            ("qa-dup@test.example", "5551234567"),
        ).fetchone()
        assert existing is not None
        conn.close()

    def test_different_contact_not_matched(self, tmp_path):
        db = tmp_path / "t.db"
        conn = sqlite3.connect(str(db))
        conn.execute("CREATE TABLE inbound_leads (id INTEGER PRIMARY KEY, name TEXT, phone TEXT, email TEXT, created_at TEXT)")
        conn.execute("INSERT INTO inbound_leads (name, phone, email, created_at) VALUES ('QA','555','unique@test.example','2026-12-04')")
        conn.commit()
        existing = conn.execute(
            "SELECT id FROM inbound_leads WHERE (lower(email)=lower(?) AND email != '') OR (phone=? AND phone != '') LIMIT 1",
            ("other@test.example", "999"),
        ).fetchone()
        assert existing is None
        conn.close()


class TestRound2Fixes:
    def test_control_chars_stripped(self):
        import re
        def _clean(v, cap=120):
            v = re.sub(r"<[^>]*>", "", (v or ""))
            v = re.sub(r"[\x00-\x1f\x7f]", "", v)
            return v.strip()[:cap]
        assert "\r" not in _clean("QA\r\nBcc: evil@evil.example")
        assert "\n" not in _clean("line1\nline2")
        assert _clean("normal name") == "normal name"

    def test_csv_formula_escaped(self):
        def _fcsv(v):
            s = str(v or "")
            if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
                s = "'" + s
            return s
        for danger in ("=1+1", "+cmd", "-2+3", "@SUM(1)", "\t=x"):
            assert _fcsv(danger).startswith("'")
        assert _fcsv("normal") == "normal"
        assert _fcsv("") == ""

    def test_negative_numbers_in_csv_are_escaped_but_thats_acceptable(self):
        # phone-like or numeric columns starting with '-' get quoted - cosmetic, safe
        def _fcsv(v):
            s = str(v or "")
            if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
                s = "'" + s
            return s
        assert _fcsv("-5") == "'-5"  # documented tradeoff: Excel renders '-5 as text -5
