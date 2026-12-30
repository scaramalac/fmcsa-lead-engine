"""Kit tests preserved from FleetScore v2 (tests/test_report.py) — the offline
operator reader for previously authorized EFROS v1.0 report PDFs. Import path
adapted to the repository tree; assertions verbatim."""
import unittest

from operator_tools.read_report import extract, NAMES


class HistoricalReport(unittest.TestCase):
    cover = 'EFROS PASSIVE_ONLY VERSION v1.0 TARGET fleet.example RECIPIENT Fixture TESTING DATE 2026-12-20'
    page = 'Overall posture is grade B at 76/100. 6 actionable findings Overall 76/100 ' + ' '.join(
        name + ' B 76/100 1 finding' for name in NAMES)

    def test_six_categories(self):
        r = extract(self.cover, self.page, 'fleet.example')
        self.assertEqual(len(r['categories']), 6)
        self.assertFalse(r['review_count_difference'])
        self.assertNotIn('Fixture', str(r))

    def test_domain_mismatch(self):
        with self.assertRaises(ValueError):
            extract(self.cover, self.page, 'another.example')

    def test_do_not_guess(self):
        with self.assertRaises(ValueError):
            extract(self.cover, self.page.replace('Web Security', 'Other'), 'fleet.example')


if __name__ == '__main__':
    unittest.main()
