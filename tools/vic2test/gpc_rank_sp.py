"""Проверка границы ранга в уже открытой одиночной партии Пруссии 1836 года."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import traceback
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools.chronology_import.engine_acceptance import cli, require, work_path
from check_delta import check_delta
from save_oracle import preview


BOUNDARY = {15: 690, 16: 583, 17: 2561}


def native_pairs(snapshot):
    tags = {country['id']: country['tag'] for country in snapshot['countries']}
    return sorted((row['province'], tags[row['country']]) for row in snapshot['grants'])


def check_boundary(snapshot, fixture):
    countries = {row['id']: row for row in snapshot['countries']}
    provinces = {row['id']: row for row in snapshot['provinces']}
    pru, = (row for row in countries.values() if row['tag'] == 'PRU')
    pairs = set(native_pairs(snapshot))
    for rank, number in BOUNDARY.items():
        p = provinces[number]
        owner = countries[p['owner']]
        require(pru['primary_culture'] in p['dominant_cultures'],
                f'В провинции {number} не преобладает основная культура PRU')
        if fixture:
            require(owner['overall_rank'] == rank and owner['id'] != pru['id'] and pru['id'] not in p['cores'],
                    f'Не исполнена подготовка провинции {number} для ранга {rank}: {owner}, {p}')
            require(((number, 'PRU') in pairs) == (rank == 17),
                    f'Неожиданное право PRU на провинцию {number} у владельца на месте {rank}')
        else:
            require(owner['id'] == pru['id'], f'Ожидалась провинция Пруссии {number} на старте 1836')


def run(environment, output):
    environment, output = map(work_path, (environment, output))
    meta = json.loads((environment / 'environment.json').read_text(encoding='utf8'))
    game, user = environment / 'game', environment / 'userdata'
    require(Path(meta['game']).resolve() == game and Path(meta['userdata']).resolve() == user and
            Path((game / 'userdir.txt').read_text(encoding='ascii').strip()).resolve() == user,
            'Не подтверждена изоляция игры и профиля')
    saves = user / 'save games'
    require(saves.resolve() == saves and saves.is_dir(), 'Сейвы находятся вне тестового профиля')
    prefix = 'rank' + uuid.uuid4().hex[:7]
    report = dict(ok=False, commands=[], saves={}, snapshots={},
                  executable_sha256=cli.digest(game / 'v2game.exe'),
                  gpc_sha256=cli.digest(game / 'z_CreatineCore/dll_Submods/ccore_great_power_culture_cores.dll'))

    def call(cmd, wait=False):
        result = (cli.wait_request if wait else cli.request)(environment, cmd, 180)
        report['commands'].append(dict(command=cmd, result=result))
        require(result.get('ok') is True, f'{cmd}: {result}')
        return result

    def event(tag, number):
        if tag == 'PRU':
            call(f'event-fire-chosen PRU {number}')
            call('event-select PRU 0', wait=True)
        else:
            call(f'event-fire {tag} {number}')

    def debug(operation, suffix):
        name = prefix + suffix
        result = call(f'culture-cores-{operation} {name}')
        path = Path(result['path']).resolve()
        require(path == user / 'gpc-debug' / (name + '.json'), 'Неверный путь снимка GPC')
        report['snapshots'][suffix] = dict(path=str(path), sha256=cli.digest(path))
        snapshot = json.loads(path.read_text(encoding='utf8'))
        require(snapshot['multiplayer'] is False and snapshot['operation'] == operation, 'Неверный снимок')
        return snapshot

    def save(suffix):
        name = prefix + suffix
        path = saves / (name + '.v2')
        require(not path.exists(), 'Имя выходного сейва уже занято')
        call('save-native ' + name)
        report['saves'][suffix] = dict(path=str(path), sha256=cli.digest(path))
        return path

    with output.open('x', encoding='utf8') as stream:
        try:
            status = call('status')
            require(status['campaign_loaded'] and status['paused'] and not status['multiplayer'] and
                    status['console_captured'] and not status['advance_target'], 'Нужна открытая SP-кампания на паузе')
            state = call('culture-cores-status')
            require(state['installed'] and state['enabled'] == 1 and not state['failed'], 'Модуль GPC выключен')
            source = save('s').read_bytes()
            require(re.search(rb'(?m)^player="PRU"\r?$', source) and re.search(rb'(?m)^date="1836\.', source),
                    'Нужна исходная партия Пруссии 1836 года')
            if not state['has_schedule'] or state['completed_raw_date'] != status['date_raw']:
                advanced = subprocess.run([sys.executable, '-B', str(Path(cli.__file__)), 'advance', '--environment',
                    str(environment), '--days', '1', '--auto-events', '--timeout', '240'], capture_output=True,
                    encoding='utf8', env=dict(os.environ, PYTHONIOENCODING='utf-8'), timeout=300)
                report['initial_advance'] = json.loads(advanced.stdout)
                require(advanced.returncode == 0 and report['initial_advance'].get('completed') is True,
                        str(report['initial_advance']))
            phase = cli.wait_gpc_phase(environment, 30)
            require(phase.get('gpc_phase_required') is True and phase['ok'], str(phase))
            initial = debug('snapshot', 'init')
            check_boundary(initial, False)
            ranked = {rank: [c['tag'] for c in initial['countries'] if c['exists'] and c['overall_rank'] == rank]
                      for rank in BOUNDARY}
            require(all(len(tags) == 1 and tags != ['PRU'] for tags in ranked.values()), str(ranked))
            report['boundary'] = {rank: dict(tag=tags[0], province=BOUNDARY[rank]) for rank, tags in ranked.items()}
            event('PRU', 3997210)
            for tags in ranked.values():
                event(tags[0], 3997212)
            event('PRU', 3997211)
            proposed = debug('preview', 'pre')
            check_boundary(proposed, True)
            before = save('b')
            gp = [c['tag'] for c in proposed['countries'] if c['exists'] and c['great_power']]
            oracle = preview(before, game, gp)
            protected = sorted(c['tag'] for c in proposed['countries'] if c['exists'] and c['overall_rank'] <= 16)
            require(protected == oracle['protected_owners'], 'Срез штатного rank = 16 отличается от GPC')
            report['protected_owners'] = protected
            expected = sorted((p['province'], p['country']) for p in oracle['additions'])
            require(native_pairs(proposed) == expected and {'PRU', 'AUS'} <= {tag for _, tag in expected},
                    'Предварительный расчёт или тестовые технологии расходятся с oracle')
            before_oracle = output.with_name(prefix + '-oracle.json')
            with before_oracle.open('x', encoding='utf8') as file:
                json.dump(oracle, file, ensure_ascii=False)
            report['before_oracle'] = str(before_oracle)
            applied = debug('run', 'run')
            require(applied['raw_date'] == proposed['raw_date'] and applied['result']['committed'] and
                    applied['result']['added'] == len(expected) and native_pairs(applied) == expected,
                    'Выдача расходится с предварительным расчётом')
            after = save('a')
            again = debug('preview', 'post')
            require(again['raw_date'] == proposed['raw_date'] and not again['grants'], 'Повторная выдача на паузе')
            delta = check_delta(before_oracle, after, game, gp, require_no_remaining=True)
            report['delta'] = delta
            require(delta['ok'], 'Корки в итоговом сохранении расходятся с независимым расчётом')
            report['by_country'] = dict(Counter(tag for _, tag in expected))
            report['ok'] = True
        except BaseException:
            report['error'] = traceback.format_exc()
            raise
        finally:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--environment', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = run(args.environment, args.output)
    print(json.dumps(dict(ok=result['ok'], by_country=result['by_country'])))
