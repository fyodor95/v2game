"""Отрицательные проверки независимого валидатора первой корки."""
import copy
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from tools.culture_religion import validate as v
from tools.chronology_import.test_validate_core_events import FIRST, SPREAD as LEGACY_SPREAD, LOC

SPREAD = LEGACY_SPREAD.replace('SAX = {', '"SAX" = {')

class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root/'events').mkdir(); (self.root/'localisation').mkdir()
        (self.root/'decisions').mkdir(); (self.root/'common').mkdir()
        (self.root/'common/countries.txt').write_text('\n'.join(f'{tag} = "countries/{tag}.txt"' for tag in ('SAX','GER','PHI','PAN','D01','REB')), encoding='ascii')
        (self.root/'localisation/adding_cores.csv').write_bytes(LOC.encode('cp1251'))
        self.row = dict(culture='north_german',religion='protestant',main='SAX',union='GER',
                        dynamic_fallback=None,first=['SAX'],spread=['SAX'])
        self.model = dict(rows=[self.row],spread={('north_german','SAX')},
                          countries={'SAX':dict(religion='protestant',civilized=False)})
        self.first = re.sub(r'(?<!\w)culture = north_german', 'culture = north_german pop_majority_religion = protestant', FIRST)
        self.first = self.first.replace('exists = no primary_culture', 'country_religion = protestant exists = no primary_culture')
        self.first = self.first.replace('SAX = {', '"SAX" = {')
    def check(self, first=None, spread=SPREAD):
        (self.root/'events/adding_cores.txt').write_bytes(((self.first if first is None else first)+spread).encode('cp1251'))
        with patch.object(v,'build_model',return_value=self.model): return v.validate(self.root)
    def test_every_registered_country_scope_requires_quotes(self):
        for tag in ('PHI','PAN','SAX','GER','REB'):
            with self.subTest(tag=tag):
                self.row.update(main=tag,first=[tag]);self.model['spread']={('north_german',tag)}
                self.model['countries']={tag:dict(religion='protestant',civilized=False)}
                # Не выбираем GER как юнион: здесь проверяется обычная страна.
                self.row['union'] = None
                first=self.first.replace('SAX',tag);spread=SPREAD.replace('SAX',tag)
                self.assertTrue(self.check(first,spread)['ok'])
                self.assertFalse(self.check(first.replace('"'+tag+'"',tag),spread)['ok'])
    def test_country_event_rejected(self):
        self.assertFalse(self.check(self.first.replace('province_event','country_event'))['ok'])
    def test_triggered_only_rejected(self):
        self.assertFalse(self.check(self.first.replace('id = 24001','is_triggered_only = yes id = 24001'))['ok'])
    def test_localization_references_checked(self):
        for name in ('EVTNAME','EVTDESC','EVTOPTA'):
            self.assertFalse(self.check(self.first.replace(name+'24001',name+'wrong'))['ok'])
    def test_valid(self): self.assertTrue(self.check()['ok'])
    def test_religion_missing(self): self.assertFalse(self.check(self.first.replace('pop_majority_religion = protestant',''))['ok'])
    def test_changed_country_religion_guard_missing(self): self.assertFalse(self.check(self.first.replace('country_religion = protestant',''))['ok'])
    def test_partial_recheck(self):
        self.assertFalse(self.check(self.first.replace('pop_majority_religion = protestant','',1))['ok'])
    def test_civilization_required(self):
        self.model['countries']['SAX']['civilized']=True
        self.assertFalse(self.check()['ok'])
        self.assertTrue(self.check(self.first.replace('owner = { NOT','owner = { civilized = yes NOT'))['ok'])
    def test_per_pair_normalization(self):
        self.row['first'].append('GER')
        result=self.check(); self.assertFalse(result['ok'])
        self.assertTrue(any('MTTH' in error for error in result['errors']))
    def test_spread_ignores_religion(self):
        self.assertFalse(self.check(spread=SPREAD.replace('controlled_by_rebels = yes','controlled_by_rebels = yes pop_majority_religion = protestant'))['ok'])
    def test_spread_dedup(self): self.assertFalse(self.check(spread=SPREAD+SPREAD.replace('24002','24003'))['ok'])
    def test_dynamic_primary_and_religion(self):
        self.row.update(main='D01',first=['D01'],dynamic_fallback='D01'); self.model['spread']={('north_german','D01')}
        first=self.first.replace('SAX','D01').replace('country_religion = protestant ','').replace('primary_culture = north_german ','')
        first=first.replace('add_core = D01','add_core = D01 owner = { "D01" = { primary_culture = north_german religion = protestant } }')
        self.assertTrue(self.check(first,SPREAD.replace('SAX','D01'))['ok'])
        self.assertFalse(self.check(first.replace('primary_culture = north_german','add_accepted_culture = north_german'),SPREAD.replace('SAX','D01'))['ok'])
        self.assertFalse(self.check(first.replace('religion = protestant }','religion = catholic }'),SPREAD.replace('SAX','D01'))['ok'])
    def test_full_active_set_and_empty_scopes_checked(self):
        other = self.root/'decisions/other.txt'
        other.write_bytes(b'political_decisions={PHI={potential={REB={}} allow={} effect={tag=PHI}}}')
        result = self.check()
        self.assertFalse(result['ok'])
        self.assertTrue(any('other.txt' in error for error in result['errors']))
        other.write_bytes(other.read_bytes().replace(b'REB={}', b'"REB"={}'))
        self.assertTrue(self.check()['ok'])
        (self.root/'events/other.txt').write_bytes(b'country_event={id=999 option={D01={}}}')
        self.assertFalse(self.check()['ok'])
    def test_canonical_only_normalizes_registered_block_keys(self):
        tags={'PRU','D01'}
        self.assertEqual(v.canonical(v.parse('"PRU"={"D01"={}}'),tags), v.canonical(v.parse('PRU={D01={}}'),tags))
        self.assertNotEqual(v.canonical(v.parse('"UNKNOWN"={}'),tags), v.canonical(v.parse('UNKNOWN={}'),tags))
        self.assertNotEqual(v.canonical(v.parse('"PRU"=yes'),tags), v.canonical(v.parse('PRU=yes'),tags))

if __name__=='__main__': unittest.main()
