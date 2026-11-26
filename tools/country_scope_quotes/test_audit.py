"""Аудит проверяется независимо от производственного преобразователя autogen."""
from pathlib import Path
import tempfile
import unittest

from tools.country_scope_quotes import audit as a


TAGS = {b'PRU', b'D01', b'PHI', b'PAN', b'REB'}
BEFORE = (b'country_event={id=10 trigger={PRU #comment\r\n = #more\n { D01={} }} '
          b'option={PHI={ PAN={} } "REB"={} add_core=PHI tag=PAN '
          b'THIS={} FROM={} AND={} NOT={} 546={} '
          b'text="PRU = { # \\\"D01\\\" }"}} # PAN = {\r\n')
AFTER = (BEFORE.replace(b'PRU #comment', b'"PRU" #comment').replace(b' D01={}', b' "D01"={}')
         .replace(b'PHI={', b'"PHI"={').replace(b' PAN={}', b' "PAN"={}'))
DECISION = b'political_decisions={PRU={potential={PHI={}} allow={} effect={tag=PRU}}}'
DECISION_AFTER = DECISION.replace(b'PHI={}', b'"PHI"={}')


class LexerTests(unittest.TestCase):
    def test_exact_restoration_comments_strings_empty_and_service_scopes(self):
        result, old, new = a.compare_file(BEFORE, AFTER, TAGS, 'events')
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(result['added_quote_pairs'], 4)
        self.assertEqual(result['country_scopes'], 5)
        self.assertTrue(result['byte_restored'])
        self.assertEqual([token.value for token in new['scopes']], [b'PRU', b'D01', b'PHI', b'PAN', b'REB'])
        self.assertEqual(old['events'], [(10, 0)])

    def test_decision_identifier_is_not_country_scope(self):
        result, _, new = a.compare_file(DECISION, DECISION_AFTER, TAGS, 'decisions')
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(result['added_quote_pairs'], 1)
        self.assertEqual(new['decisions'], [('PRU', 21)])
        result, _, _ = a.compare_file(DECISION, DECISION_AFTER.replace(b'PRU={', b'"PRU"={'), TAGS, 'decisions')
        self.assertFalse(result['byte_restored'])

    def test_repeat_is_byte_identical(self):
        result, _, _ = a.compare_file(AFTER, AFTER, TAGS, 'events')
        self.assertTrue(result['ok'])
        self.assertEqual(result['added_quote_pairs'], 0)
        self.assertFalse(result['changed'])

    def test_cp1251_and_standalone_cr_comment_preserved(self):
        raw = 'country_event={id=10 # Комментарий с ё\rtrigger={PRU={}} title="Русский текст"}'.encode('cp1251')
        quoted = raw.replace(b'PRU={}', b'"PRU"={}')
        result, _, _ = a.compare_file(raw, quoted, TAGS, 'events')
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(result['added_quote_pairs'], 1)

    def test_unrelated_byte_changes_are_rejected(self):
        for modified in (AFTER.replace(b'\r\n', b'\n'), AFTER + b' ',
                         AFTER.replace(b'add_core=PHI', b'add_core="PHI"'),
                         AFTER.replace(b'THIS={}', b'"THIS"={}'),
                         AFTER.replace(b'id=10', b'id=11'),
                         AFTER.replace(b'# PAN = {', b'# "PAN" = {')):
            with self.subTest(modified=modified):
                result, _, _ = a.compare_file(BEFORE, modified, TAGS, 'events')
                self.assertFalse(result['ok'])
                self.assertFalse(result['byte_restored'])

    def test_missing_or_removed_country_quotes_rejected(self):
        result, _, _ = a.compare_file(BEFORE, BEFORE, TAGS, 'events')
        self.assertFalse(result['ok']); self.assertEqual(result['unquoted_country_scopes'], 4)
        result, _, _ = a.compare_file(BEFORE, AFTER.replace(b'"REB"', b'REB'), TAGS, 'events')
        self.assertFalse(result['ok'])
        self.assertTrue(any('исходные кавычки' in error for error in result['errors']))

    def test_parse_failures_are_explicit(self):
        for raw in (b'x={', b'x="abc', b'x="abc\\', b'}', b'=', b'x=', b'x=}', b'{x=1}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError): a.parse(raw)
        for raw in (b'country_event={}', b'country_event={id=1 id=2}', b'country_event={id=x}', b'PRU={}'): 
            with self.subTest(raw=raw), self.assertRaises(ValueError): a.inspect(raw,TAGS,'events')


class TreeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.before, self.after = (Path(self.tmp.name) / side for side in ('before', 'after'))
        for root in (self.before, self.after):
            for directory in ('common', 'events', 'decisions'): (root / directory).mkdir(parents=True)
            (root / 'common/countries.txt').write_bytes(b'\r\n'.join(tag + b'="countries/x.txt"' for tag in sorted(TAGS)))
            (root / 'events/one.txt').write_bytes(BEFORE if root == self.before else AFTER)
            (root / 'decisions/one.txt').write_bytes(DECISION if root == self.before else DECISION_AFTER)
            (root / 'events_id_list.txt').write_bytes(b'\r\nAll ids given below.\r\n10\r\n')
            (root / 'decisions_id_list.txt').write_bytes(b'\r\nAll ids are printed below.\r\nPRU\r\n')

    def test_complete_tree_and_read_only_inputs(self):
        initial = {path: path.read_bytes() for root in (self.before,self.after) for path in root.rglob('*.txt')}
        result = a.audit(self.before,self.after)
        self.assertTrue(result['ok'], result['errors'])
        self.assertTrue(result['complete'])
        self.assertEqual(result['statistics'], dict(files=2,changed_files=2,added_quote_pairs=5,
                                                   country_scopes=6,unquoted_country_scopes=0,events=1,decisions=1))
        self.assertTrue(all(path.read_bytes() == raw for path,raw in initial.items()))
        self.assertTrue(a.unquoted_scopes(self.after)['ok'])
        self.assertEqual(a.unquoted_scopes(self.before)['unquoted_country_scopes'],5)

    def test_registry_change_rejected(self):
        path=self.after/'common/countries.txt'; path.write_bytes(path.read_bytes()+b'\nNEW="countries/new.txt"')
        result=a.audit(self.before,self.after)
        self.assertFalse(result['ok']); self.assertTrue(any('реестр' in e for e in result['errors']))

    def test_missing_file_rejected(self):
        (self.after/'events/extra.txt').write_bytes(b'country_event={id=20}')
        result=a.audit(self.before,self.after)
        self.assertFalse(result['ok']); self.assertEqual(result['added_files'],['events/extra.txt'])

    def test_id_list_discrepancy_and_byte_change_rejected(self):
        (self.after/'events_id_list.txt').write_bytes(b'\nAll ids given below.\n11\n')
        result=a.audit(self.before,self.after)
        self.assertFalse(result['ok'])
        self.assertTrue(any('фактических' in e for e in result['errors']))
        self.assertTrue(any('байты списка' in e for e in result['errors']))

    def test_cross_file_duplicate_reports_both_origins(self):
        for root in (self.before,self.after): (root/'events/two.txt').write_bytes(b'province_event={id=10}')
        result=a.audit(self.before,self.after)
        self.assertFalse(result['ok'])
        self.assertTrue(any('one.txt' in e and 'two.txt' in e and 'повторный' in e for e in result['errors']))


if __name__ == '__main__':
    unittest.main()
