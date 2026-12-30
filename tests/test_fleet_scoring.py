import json
import unittest

from app.fleet_scoring import INDICATORS, WEIGHTS, overall, score_headers, score_saved_results

BASE = {"Strict-Transport-Security": "max-age=31536000",
        "Content-Security-Policy": "default-src 'none'; script-src 'self'; frame-ancestors 'self'",
        "X-Content-Type-Options": "nosniff", "X-Frame-Options": "SAMEORIGIN",
        "Referrer-Policy": "strict-origin-when-cross-origin"}
SAVED = [{"header": k, "value": v, "status": "IGNORED"} for k, v in BASE.items()]


def result(extras=None):
    return score_headers({**BASE, **(extras or {})}, complete_https_html=True)


def full(score=100):
    return {k: dict(scope=k, coverage_pct=100, score=score, complete=True) for k in WEIGHTS}


class HeaderIndicators(unittest.TestCase):
    def test_scales(self):
        self.assertEqual(sum(WEIGHTS.values()), 100)
        self.assertEqual(sum(m for _, m in INDICATORS.values()), 100)
        self.assertEqual(result()["score"], 100)
        self.assertEqual(result()["coverage_pct"], 100)

    def test_unknown_by_default(self):
        for data in [score_headers(BASE), score_headers(None, complete_https_html=True),
                     score_headers(BASE, complete_https_html="true")]:
            self.assertIsNone(data["score"])
            self.assertEqual(data["coverage_pct"], 0)
            self.assertTrue(all(r["value"] is None for r in data["all"]))

    def test_known_absence(self):
        data = score_headers([], complete_https_html=True)
        self.assertEqual((data["score"], data["coverage_pct"]), (0, 100))

    def test_deprecated_header_neutral(self):
        for value in ["0", "1", "1; mode=block", ""]:
            self.assertEqual(result({"X-XSS-Protection": value}), result())

    def test_short_and_zero_duration(self):
        for age, score in [(0, 75), (1, 87), (31535999, 87), (31536000, 100)]:
            self.assertEqual(result({"Strict-Transport-Security": f"max-age={age}"})["score"], score)

    def test_hsts_extensions(self):
        self.assertEqual(result({"Strict-Transport-Security":
                                 'max-age="31536000"; includeSubDomains; preload'})["score"], 100)

    def test_hsts_ambiguity(self):
        for raw in ["max-age=100; max-age=0", "max-age=-1", "max-age=31536000x"]:
            r = result({"Strict-Transport-Security": raw})
            self.assertIsNone(r["score"])
            self.assertEqual(r["coverage_pct"], 75)

    def test_report_only_is_not_enforced(self):
        r = result({"Content-Security-Policy": "", "Content-Security-Policy-Report-Only":
                    BASE["Content-Security-Policy"]})
        self.assertEqual(r["score"], 70)

    def test_frame_ancestors_overrides_frame_options(self):
        r = result({"Content-Security-Policy": "default-src 'none'; frame-ancestors *"})
        self.assertEqual(r["score"], 80)

    def test_frame_control_counted_once(self):
        self.assertEqual(result({"X-Frame-Options": ""})["score"], 100)
        self.assertEqual(result({"Content-Security-Policy": "default-src 'none'",
                                 "X-Frame-Options": ""})["score"], 80)

    def test_review_custom_policy(self):
        for p in ["script-src 'self' https:; object-src 'none'", "script-src 'none'; script-src *",
                  "script-src 'self'; script-src-elem 'self'", "script-src 'self', object-src 'none'"]:
            self.assertIsNone(result({"Content-Security-Policy": p})["score"])

    def test_content_type(self):
        self.assertEqual(result({"X-Content-Type-Options": "other"})["score"], 85)

    def test_referrer_preference(self):
        self.assertEqual(result({"Referrer-Policy": "unsafe-url, no-referrer"})["score"], 100)
        self.assertEqual(result({"Referrer-Policy": "no-referrer, unsafe-url"})["score"], 90)

    def test_case_and_order(self):
        pairs = [(k.upper(), v.upper()) for k, v in reversed(list(BASE.items()))]
        self.assertEqual(score_headers(pairs, complete_https_html=True), result())

    def test_duplicate_header(self):
        pairs = [*BASE.items(), ("strict-transport-security", "max-age=0")]
        r = score_headers(pairs, complete_https_html=True)
        self.assertIsNone(r["score"])
        self.assertEqual(r["coverage_pct"], 75)

    def test_input_limits(self):
        for bad in [42, "", b"", {"": ""}, {"a b": "bad"}, "not headers", [("x", "x")]*257, [("X-Frame-Options", "x"*16385)],
                    [("Referrer-Policy", "value\r\n")], [["other"]], {"Referrer-Policy": 3}]:
            self.assertIsNone(score_headers(bad, complete_https_html=True)["score"])

    def test_no_raw_evidence(self):
        r = result({"Set-Cookie": "privateCookie", "Referrer-Policy": "privateReferrer"})
        self.assertNotIn("private", json.dumps(r))

    def test_saved_evidence_excludes_grades(self):
        bogus = [dict(row, status="WEAK", issues=[{"severity": "CRITICAL"}]) for row in SAVED]
        self.assertEqual(score_saved_results(bogus, complete_https_html=True), result())
        self.assertIsNone(score_saved_results(bogus)["score"])

    def test_incomplete_export(self):
        for rows in [SAVED[1:], SAVED + SAVED, [], [None], {"score": 99}]:
            self.assertIsNone(score_saved_results(rows, complete_https_html=True)["score"])

    def test_confirmed_absence_in_saved_evidence(self):
        rows = [dict(x, value="") if x["header"] == "Referrer-Policy" else x for x in SAVED]
        self.assertEqual(score_saved_results(rows, complete_https_html=True)["score"], 90)


class PublicationPolicy(unittest.TestCase):
    def test_scope_guard(self):
        self.assertEqual(overall({})["pending"], list(WEIGHTS))
        for report in [result(), dict(result(), complete=True), {"score": 100, "method": "2.0"}]:
            r = overall(dict(full(), web_security=report))
            self.assertIsNone(r["score"])
            self.assertEqual(r["pending"], ["web_security"])

    def test_partial_or_bad_values_block(self):
        for field, value in [("complete", False), ("score", 101), ("score", -1),
                             ("score", True), ("score", None), ("coverage_pct", 99)]:
            data = full()
            data["email_security"][field] = value
            r = overall(data)
            self.assertIsNone(r["score"])
            self.assertEqual(r["coverage_pct"], 70)

    def test_weights_and_rounding(self):
        self.assertEqual(overall(full(0))["score"], 0)
        self.assertEqual(overall(full(100))["score"], 100)
        for key, weight in WEIGHTS.items():
            data = full(0)
            data[key]["score"] = 100
            self.assertEqual(overall(data)["score"], weight)
        data = full(0)
        data["compliance_signals"]["score"] = 10
        self.assertEqual(overall(data)["score"], 1)

    def test_unknown_key_rejected(self):
        with self.assertRaises(ValueError):
            overall({"header_score": 100})


if __name__ == "__main__":
    unittest.main()
