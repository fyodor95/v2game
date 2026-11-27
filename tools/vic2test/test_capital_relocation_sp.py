"""Границы независимого расчёта по штатному формату .v2 и проверка следа эффекта."""
import tempfile
import unittest
from pathlib import Path

from tools.vic2test.capital_relocation_fixture import inspect
from tools.vic2test.capital_relocation_sp import ROOT, accelerate, check_outcome, scan_log


def save(populations, previous=None, duplicate_core=False):
    rows = ['ENG=\n{\n\tcapital=1\n\tprimary_culture="british"\n',
            '\tculture={ "british" "scottish" "scottish" }\n']
    if previous:
        rows.append(f'\thistory={{ 1835.1.1={{ capital={previous} }} }}\n')
    rows.append('\tstate={ provinces={ 1 2 } }\n}\n')
    for i, populations_by_culture in enumerate(populations, 1):
        rows.append(f'{i}=\n{{\n\towner="ENG"\n')
        if duplicate_core and i == 2:
            rows.extend(['\tcore="ENG"\n'] * 2)
        for culture, size in populations_by_culture:
            rows.append(f'\tfarmers={{ {culture}=catholic size={size} }}\n')
        rows.append('}\n')
    return ''.join(rows).encode('ascii')


class CapitalRelocationTest(unittest.TestCase):
    def test_empty_capital_requires_positive_total_and_primary(self):
        for other, expected in (([], []), ([('french', 10)], []), ([('british', 1)], [2])):
            with self.subTest(other=other):
                self.assertEqual(inspect(save([[], other]), ROOT)['candidates'], expected)

    def test_thresholds_and_duplicate_accepted_cultures(self):
        capital = [('british', 3), ('scottish', 2), ('french', 5)]
        for primary, accepted, expected in ((50, 50, [2]), (50, 49, []), (49, 51, [])):
            with self.subTest(primary=primary, accepted=accepted):
                actual = inspect(save([capital, [('british', primary), ('scottish', accepted)]], previous=3), ROOT)
                self.assertEqual(actual['supported'], 5)
                self.assertEqual(actual['candidates'], expected)
                self.assertEqual(actual['capital_history'], [['history', '1835.1.1', 3]])

    def test_duplicate_core_rejected_after_serialization(self):
        with self.assertRaisesRegex(ValueError, 'более одной корки'):
            inspect(save([[], []], duplicate_core=True), ROOT)

    def test_capital_and_new_core_are_same_province(self):
        before = dict(capital=1, cores=[1], candidates=[2, 3])
        check_outcome(before, dict(capital=2, cores=[1, 2]), 'positive')
        with self.assertRaises(ValueError):
            check_outcome(before, dict(capital=3, cores=[1, 2]), 'positive')

    def test_acceleration_marks_the_production_event(self):
        raw = (ROOT / 'events/capital_relocation.txt').read_bytes()
        self.assertNotIn(b'cap_sp_natural_seen', raw)
        modified = accelerate(raw)
        self.assertIn(b'days = 1', modified)
        self.assertIn(b'set_country_flag = cap_sp_natural_seen', modified)

    def test_full_count_and_filter_order_in_trace(self):
        row = ('CapitalRelocation: scan tag=ENG trigger=0 capital=300 total_min=1000000 primary_min=500000 '
               'capital_total_reads=1 capital_culture_reads=1 examined=100 non_colonial=20 '
               'total_passed=4 found=1 candidates=2')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'v2dll.log'
            path.write_text(row, encoding='ascii')
            self.assertEqual(scan_log(path, 0, 'positive', 300)['scans'], 1)
            path.write_text(row.replace('total_passed=4', 'total_passed=21'), encoding='ascii')
            with self.assertRaisesRegex(ValueError, 'стоимость фильтров'):
                scan_log(path, 0, 'positive', 300)


if __name__ == '__main__':
    unittest.main()
