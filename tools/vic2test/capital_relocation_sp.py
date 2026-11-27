"""Одиночная приёмка переноса столицы на штатных сохранениях Victoria II."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import traceback
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools.chronology_import.engine_acceptance import OwnedProcess, cli, require, work_path
from tools.culture_religion.native_acceptance import wait_initialisation
from tools.vic2test.capital_relocation_fixture import inspect, prepare, sha


EVENT = 3997220
PROBE = b'''political_decisions = {
    cap_sp_check = { potential = { tag = ENG } allow = { has_capital_relocation_candidate = yes }
        effect = { } ai_will_do = { factor = 0 } }
    cap_sp_none = { potential = { tag = ENG } allow = { always = yes }
        effect = { relocate_capital_to_eligible_province = yes set_country_flag = cap_sp_completed }
        ai_will_do = { factor = 0 } }
    cap_sp_done = { potential = { tag = ENG } allow = { has_country_flag = cap_sp_completed }
        effect = { } ai_will_do = { factor = 0 } }
    cap_sp_natural = { potential = { tag = ENG } allow = { has_country_flag = cap_sp_natural_seen }
        effect = { } ai_will_do = { factor = 0 } }
}
'''


def accelerate(raw):
    source, n = re.subn(rb'(mean_time_to_happen\s*=\s*\{\s*)days\s*=\s*\d+(\s*\})', rb'\g<1>days = 1\2', raw)
    require(n == 1 and re.search(rb'\bid\s*=\s*3997220\b', raw), 'Не найден MTTH события 3997220')
    source, n = re.subn(rb'(relocate_capital_to_eligible_province\s*=\s*yes)', rb'\1 set_country_flag = cap_sp_natural_seen', source)
    require(n == 1, 'Не найден эффект события 3997220')
    return source


def check_outcome(before, after, case):
    capital = after['capital']
    before_cores = set(before['cores'])
    if case == 'negative':
        require(capital == before['capital'] and set(after['cores']) == before_cores,
                'Без кандидатов столица или корки изменились')
    else:
        require(capital in before['candidates'], f'Неподходящая новая столица {capital}')
        if case != 'natural':
            require(set(after['cores']) == before_cores | {capital},
                    'На паузе изменение корок ENG не совпадает с выбранной столицей')
        else:
            # За дни естественного прогона корки могут меняться и от других событий.
            require(capital in after['cores'], 'Государственная принадлежность новой столицы не сохранилась')
    if before.get('capital_history') or after.get('capital_history'):
        old, new = before['capital_history'], after['capital_history']
        require(new[:len(old)] == old, 'Потеряна предшествующая история столицы')
        added = new[len(old):]
        require([row[-1] for row in added] == ([] if case == 'negative' else [capital]),
                'История столицы расходится с переносом')


def scan_log(path, offset, case, capital):
    with path.open('rb') as stream:
        stream.seek(offset)
        lines = stream.read().decode('cp1251', errors='replace').splitlines()
    rows = []
    for line in lines:
        if 'CapitalRelocation: scan tag=ENG ' not in line:
            continue
        row = {key: int(value) for key, value in re.findall(r'(\w+)=(\d+)', line)}
        require(row['capital_total_reads'] == 1 and row['capital_culture_reads'] == int(row['total_passed'] > 0)
                and row['examined'] >= row['non_colonial'] >= row['total_passed'], 'Неверный порядок/стоимость фильтров')
        rows.append(row)
    full = [r for r in rows if r['capital'] == capital and not r['trigger']]
    require(full, 'Журнал не содержит полного прохода эффекта по старой столице')
    expected_count = {'positive': 2, 'negative': 0, 'zero': 1}
    if case in expected_count:
        require(any(r['candidates'] == expected_count[case] for r in full), 'Число кандидатов расходится с журналом')
    return dict(scans=len(rows), full=full)


def run(environment, fixtures, output, natural=False, zero=False, screenshot=None):
    environment, fixtures, output = map(work_path, (environment, fixtures, output))
    game, user = environment / 'game', environment / 'userdata'
    saves = user / 'save games'
    metadata = json.loads((environment / 'environment.json').read_text(encoding='utf8'))
    require(Path(metadata['game']).resolve() == game and Path(metadata['userdata']).resolve() == user and
            Path((game / 'userdir.txt').read_text(encoding='ascii').strip()).resolve() == user,
            'Не подтверждена изоляция рабочего каталога игры и профиля')
    require(saves.resolve() == saves and saves.is_dir(), 'Каталог сейвов не изолирован')
    for profile in (game, user):
        settings = profile / 'settings.txt'
        if settings.exists():
            require(settings.resolve() == settings and settings.stat().st_nlink == 1, 'Общие настройки стенда')
    require(re.search(rb'autosave\s*=\s*"NEVER"', (user / 'settings.txt').read_bytes()),
            'В профиле изолированной игры включено автосохранение')
    require((game / 'z_CreatineCore/dll_Submods/vic2_test_bridge.dll').is_file(), 'Нет тестового моста')
    manifest = json.loads((fixtures / 'manifest.json').read_text(encoding='utf8'))
    cases = ('natural',) if natural else ('zero',) if zero else ('positive', 'negative', 'zero')
    if screenshot:
        screenshot = work_path(screenshot)
        require('positive' in cases and not screenshot.exists(), 'Нужен новый снимок положительного события')
    log = game / 'z_CreatineCore/Logs/v2dll.log'
    prefix = 'cap' + uuid.uuid4().hex[:6]
    report = dict(ok=False, event=EVENT, cases={}, commands=[], executable_sha256=cli.digest(game / 'v2game.exe'))

    def checked(result):
        require(result.get('ok') is True, str(result))
        return result

    def command(value, wait=False):
        result = (cli.wait_request if wait else cli.request)(environment, value, 180)
        report['commands'].append(dict(command=value, result=result))
        return checked(result)

    def decision(name):
        result = command('decision-check ENG ' + name)
        require(result.get('potential') is True and isinstance(result.get('allow'), bool), str(result))
        return result['allow']

    def saved(suffix):
        name = prefix + suffix
        target = saves / (name + '.v2')
        require(not target.exists(), 'Имя выходного сейва занято')
        command('save-native ' + name)
        return target, inspect(target.read_bytes(), game)

    previous = environment / 'session.json'
    old_token = json.loads(previous.read_text(encoding='utf8'))['token'] if previous.exists() else None
    with output.open('x', encoding='utf8') as stream, ExitStack() as cleanup:
        try:
            event_file = game / 'events/capital_relocation.txt'
            require(event_file.resolve() == event_file and event_file.stat().st_nlink == 1, 'Файл события не изолирован')
            event = event_file.read_bytes()
            report.update(event_sha256=sha(event), source_sha256=manifest['source_sha256'], roles=manifest['roles'])
            if natural:
                event_file.write_bytes(accelerate(event))
                cleanup.callback(event_file.write_bytes, event)
                report['test_event_sha256'] = cli.digest(event_file)
            probe = game / 'decisions/capital_relocation_sp_test.txt'
            require(probe.parent.resolve() == probe.parent, 'Каталог решений не изолирован')
            with probe.open('xb') as out:
                cleanup.callback(probe.unlink)
                out.write(PROBE)
            for case in cases:
                item = manifest['cases'][case]
                require(Path(item['save']).name == item['save'], 'Некорректное имя сейва')
                src, dst = fixtures / item['save'], saves / item['save']
                require(cli.digest(src) == item['sha256'], 'Изменён сейв фикстуры')
                if not dst.exists():
                    with dst.open('xb') as out, src.open('rb') as inp:
                        shutil.copyfileobj(inp, out)
                require(dst.resolve() == dst and dst.stat().st_nlink == 1 and cli.digest(dst) == item['sha256'],
                        'Тестовый сейв был подменён')
            started = time.time()
            original_tag = os.environ.get('VIC2_CAPITAL_TRACE_TAG')
            os.environ['VIC2_CAPITAL_TRACE_TAG'] = 'ENG'
            try:
                checked(cli.start(environment, hidden=not screenshot))
            finally:
                if original_tag is None:
                    os.environ.pop('VIC2_CAPITAL_TRACE_TAG', None)
                else:
                    os.environ['VIC2_CAPITAL_TRACE_TAG'] = original_tag
                if previous.exists():
                    session = json.loads(previous.read_text(encoding='utf8'))
                    if session['token'] != old_token:
                        cleanup.callback(OwnedProcess(session['pid'], game / 'v2game.exe').stop)
            wait_initialisation(environment, started)
            for index, case in enumerate(cases):
                item = manifest['cases'][case]
                if index:
                    checked(cli.return_to_menu(environment, 240))
                checked(cli.load_campaign(environment, item['save'], 1200))
                offset = log.stat().st_size
                record = report['cases'][case] = {}
                record['trigger_before'] = decision('cap_sp_check')
                require(record['trigger_before'] == bool(item['candidates']), 'Условие расходится с суммами POP')
                _, before = saved(case[0] + '0')
                require(all(before[k] == item[k] for k in ('capital', 'candidates', 'cores', 'total', 'supported')),
                        'При загрузке изменился подготовленный мир')
                if case in ('positive', 'zero'):
                    command(f'event-fire-chosen ENG {EVENT}')
                    if screenshot and case == 'positive':
                        try:
                            deadline = time.monotonic() + 30
                            while not command('status').get('event_windows'):
                                require(time.monotonic() < deadline, 'Окно события не открылось')
                                time.sleep(.2)
                            captured = subprocess.run([sys.executable, str(ROOT / 'tools/gui_check.py'), '--pid',
                                                       str(session['pid']), '--environment', str(environment),
                                                       '--show', '--output', str(screenshot)], check=True, timeout=30,
                                                      capture_output=True, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
                            record['screenshot'] = json.loads(captured.stdout)
                        except (OSError, ValueError, subprocess.SubprocessError) as error:
                            detail = error.stderr.decode('utf8', 'replace') if getattr(error, 'stderr', None) else str(error)
                            report['screenshot_error'] = detail
                    command('event-select ENG 0', wait=True)
                elif case == 'negative':
                    require(not decision('cap_sp_done'), 'Уже установлен маркер проверки')
                    command('decision-execute ENG cap_sp_none')
                    deadline = time.monotonic() + 30
                    while not decision('cap_sp_done'):
                        require(time.monotonic() < deadline, 'Не исполнен диагностический эффект')
                        time.sleep(.2)
                else:
                    require(not decision('cap_sp_natural'), 'Событие уже произошло в исходном сейве')
                    for _ in range(4):
                        result = subprocess.run([sys.executable, str(Path(cli.__file__)), 'advance', '--environment',
                                                 str(environment), '--days', '16', '--auto-events', '--timeout', '240'],
                                                check=True, stdout=subprocess.PIPE, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
                        record.setdefault('advances', []).append(checked(json.loads(result.stdout)))
                        if decision('cap_sp_natural'):
                            break
                    else:
                        raise ValueError('Естественное событие не произошло за 64 игровых дня')
                path, after = saved(case[0] + '1')
                check_outcome(before, after, case)
                record.update(capital_before=before['capital'], candidates=before['candidates'], capital_after=after['capital'],
                              added_cores=sorted(set(after['cores']) - set(before['cores'])), save=path.name,
                              save_sha256=cli.digest(path), history_before=before['capital_history'],
                              history_after=after['capital_history'], trace=scan_log(log, offset, case, before['capital']))
                require(not decision('cap_sp_check'), 'После проверки по-прежнему есть подходящая столица')
                if case == 'positive':
                    checked(cli.return_to_menu(environment, 240))
                    checked(cli.load_campaign(environment, path.name, 1200))
                    _, reloaded = saved('rl')
                    require(reloaded['capital'] == after['capital'] and reloaded['cores'] == after['cores'] and
                            reloaded['capital_history'] == after['capital_history'] and
                            not decision('cap_sp_check'), 'Повторная загрузка изменила результат')
                    record['reload_ok'] = True
            report['mechanics_ok'] = True
            report['ok'] = 'screenshot_error' not in report
        except BaseException:
            report['error'] = traceback.format_exc()
            raise
        finally:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='operation', required=True)
    p = sub.add_parser('prepare')
    p.add_argument('--source', required=True, type=Path)
    p.add_argument('--game', default=ROOT, type=Path)
    p.add_argument('--output', required=True, type=Path)
    p = sub.add_parser('run')
    p.add_argument('--environment', required=True, type=Path)
    p.add_argument('--fixtures', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    group = p.add_mutually_exclusive_group()
    group.add_argument('--natural', action='store_true', help='Ускорить MTTH в тестовой копии и продвигать дни')
    group.add_argument('--zero', action='store_true', help='Проверить нулевую культурную базу на паузе')
    p.add_argument('--screenshot', type=Path, help='Снимок открытого окна положительного события до выбора опции')
    args = parser.parse_args()
    if args.operation == 'prepare':
        result = prepare(args.source, args.game, args.output)
        print(json.dumps(result['roles']))
    else:
        result = run(args.environment, args.fixtures, args.output, args.natural, args.zero, args.screenshot)
        raise SystemExit(0 if result['ok'] else 1)
