"""Фикстуры ENG и независимый расчёт по исходным POP штатного сохранения."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re

from tools.chronology_import.engine_acceptance import Spans, identifiers, require, scalar, sha, work_path


# Штатный сериализатор начинает корневой блок и закрывает его в первой колонке.
# Внутреннее содержимое выбранного блока разбирает обычный парсер Clausewitz.
ROOT_BLOCK = re.compile(r'(?m)^([A-Z0-9]{3}|\d+)=\r?\n\{\r?$')
END_BLOCK = re.compile(r'(?m)^\}\r?$')
OWNER = re.compile(r'(?m)^\towner="([A-Z0-9]{3})"\r?$')
CORE = re.compile(r'(?m)^\tcore="ENG"\r?$')


def read_blocks(source):
    entries = {}
    for start in ROOT_BLOCK.finditer(source):
        end = END_BLOCK.search(source, start.end())
        require(end is not None and start[1] not in entries, 'Незакрытый или повторный блок сейва')
        entries[start[1]] = start.start(), end.start() + 1
    return entries


def parsed(source, extent):
    fragment = source[slice(*extent)]
    node, = Spans(fragment).roots()
    return node


def country_data(country):
    states = {}
    for state in country.fields('state'):
        colonial = int(scalar(state, 'is_colonial', '0')) > 0
        for province in state.single('provinces').value:
            number = int(province.value)
            require(number not in states, f'Повтор провинции {number} в областях ENG')
            states[number] = colonial
    primary = scalar(country, 'primary_culture')
    accepted = {item.value for block in country.fields('culture') for item in block.value}
    return int(scalar(country, 'capital')), primary, accepted, states


def pop_rows(province, types, cultures):
    for pop in province.value:
        if pop.key not in types:
            continue
        pair, = [item for item in pop.value if item.key in cultures]
        size = pop.single('size')
        yield pair, size


def capital_entries(country):
    """Если сериализатор экспортирует историю страны, сохраняем путь с датой и ID столицы."""
    entries = []

    def visit(node, path):
        for child in node.value:
            if child.key == 'capital' and isinstance(child.value, str):
                entries.append([*path, int(child.value)])
            elif isinstance(child.value, list):
                visit(child, [*path, child.key])

    for entry in country.value:
        if isinstance(entry.value, list) and (entry.key == 'history' or re.fullmatch(r'\d+\.\d+\.\d+', entry.key or '')):
            visit(entry, [entry.key])
    return entries


def inspect(raw, game):
    text = raw.decode('cp1251')
    blocks = read_blocks(text)
    country = parsed(text, blocks['ENG'])
    capital, primary, accepted, states = country_data(country)
    cultures = identifiers(game / 'common/cultures.txt')
    types = {path.stem for path in (game / 'poptypes').glob('*.txt')}
    cores, candidates, counts = set(), [], {}
    for key, extent in blocks.items():
        if not key.isdigit():
            continue
        number = int(key)
        matches = list(CORE.finditer(text, *extent))
        require(len(matches) < 2, f'В провинции {number} более одной корки ENG')
        if matches:
            cores.add(number)
        owner = OWNER.search(text, *extent)
        owned = bool(owner and owner[1] == 'ENG')
        require(owned == (number in states), f'Не совпали владелец и область провинции {number}')
        if owned:
            by_culture = Counter()
            for pair, size in pop_rows(parsed(text, extent), types, cultures):
                by_culture[pair.key] += int(size.value)
            counts[number] = by_culture
    supported = sum(counts[capital][culture] for culture in accepted | {primary})
    total = sum(counts[capital].values())
    for number, pops in counts.items():
        if (number != capital and not states[number] and sum(pops.values()) >= max(1, 10 * total)
                and pops[primary] >= max(1, 10 * supported)):
            candidates.append(number)
    return dict(capital=capital, total=total, supported=supported, primary=primary,
                candidates=sorted(candidates), cores=sorted(cores), capital_history=capital_entries(country))


def replacements(text, extent, types, cultures, totals, names):
    # Сохраняем профессии, ID и религию каждого POP. Суммы целые и точные.
    rows = list(pop_rows(parsed(text, extent), types, cultures))
    require(len(rows) >= len(names), 'В тестовой провинции слишком мало POP')
    changes = []
    for group, (total, name) in enumerate(zip(totals, names, strict=True)):
        part = rows[group::len(names)]
        size, remainder = divmod(total, len(part))
        require(size > 0, 'Численность отдельного POP должна быть положительной')
        for index, (pair, field) in enumerate(part):
            changes += [(extent[0] + pair.key_start, extent[0] + pair.key_end, name),
                        (extent[0] + field.start, extent[0] + field.end, str(size + int(index < remainder)))]
    return changes


def apply(text, changes):
    out = []
    last = 0
    for start, end, value in sorted(changes):
        require(last <= start <= end, 'Пересечение замен в фикстуре')
        out += [text[last:start], value]
        last = end
    out.append(text[last:])
    return ''.join(out).encode('cp1251')


def prepare(source, game, output):
    output = work_path(output)
    require(not output.exists(), 'Каталог фикстуры уже существует')
    raw = source.read_bytes()
    text = raw.decode('cp1251')
    blocks = read_blocks(text)
    capital, primary, accepted, states = country_data(parsed(text, blocks['ENG']))
    require(primary == 'british' and 'scottish' in accepted and 'french' not in accepted,
            'Нужна ENG с основной british, признанной scottish и непризнанной french')
    types = {p.stem for p in (game / 'poptypes').glob('*.txt')}
    cultures = identifiers(game / 'common/cultures.txt')
    available = sorted(n for n in states if n != capital and
                       len(list(pop_rows(parsed(text, blocks[str(n)]), types, cultures))) >= 3)
    domestic = [n for n in available if not states[n]]
    require(len(domestic) >= 4 and any(states[n] for n in available), 'Нужны четыре штата и колония ENG')
    first, second, short_total, short_primary = domestic[:4]
    colony = next(n for n in available if states[n])
    foreign = next(int(key) for key, extent in blocks.items() if key.isdigit()
                   and (owner := OWNER.search(text, *extent)) and owner[1] == 'PRU'
                   and len(list(pop_rows(parsed(text, extent), types, cultures))) >= 3)
    player, = re.finditer(r'(?m)^player="([A-Z0-9]{3})"\r?$', text)
    names = (primary, 'scottish', 'french')
    roles = dict(capital=capital, first=first, second=second, short_total=short_total,
                 short_primary=short_primary, colony=colony, foreign=foreign)
    manifest = dict(source=str(source.resolve()), source_sha256=sha(raw), roles=roles, cases={})
    output.mkdir(parents=True)
    for case in ('positive', 'negative', 'natural', 'zero'):
        # Столица: всего 100000; основная и признанная вместе 50000.
        values = {capital: (20000, 30000, 50000), first: (500000, 200000, 300000),
                  second: (600000, 200000, 300000), short_total: (600000, 200000, 199999),
                  short_primary: (499999, 500001, 100000), colony: (700000, 200000, 300000),
                  foreign: (700000, 200000, 300000)}
        if case == 'negative':
            values[first] = values[second] = values[short_primary]
        if case == 'natural':
            # Запас для роста и миграции между загрузкой и естественным событием.
            values[first] = (2000000, 300000, 300000)
            for n in (second, short_total, short_primary):
                values[n] = (100000, 100000, 100000)
        edits = [(*player.span(1), 'ENG')]
        for number, totals in values.items():
            extent = blocks[str(number)]
            group_names = names
            if case == 'zero':
                # Сохраняем ссылки на все POP. При нулевой культурной базе
                # кандидат с единственным человеком основной культуры проходит.
                if number == capital:
                    group_names, totals = ('french',), (100000,)
                elif number == first:
                    # Первый POP — ровно один человек primary. Остальные
                    # сохраняют объём выше порога даже после такой замены.
                    extra = replacements(text, extent, types, cultures, (2000000,), ('french',))
                    extra[0] = (*extra[0][:2], primary)
                    extra[1] = (*extra[1][:2], '1')
                    edits.extend(extra)
                    continue
                elif number not in (colony, foreign):
                    group_names, totals = ('scottish',), (1500000,)
            edits.extend(replacements(text, extent, types, cultures, totals, group_names))
        for n in (first, second):
            extent = blocks[str(n)]
            core = list(CORE.finditer(text, *extent))
            require(len(core) <= 1, f'Повтор корки ENG в {n}')
            if case == 'natural' and n == first:
                if not core:
                    edits.append((extent[1]-1, extent[1]-1, '\tcore="ENG"\r\n'))
            elif core:
                edits.append((*core[0].span(), ''))
        saved = apply(text, edits)
        expected = inspect(saved, game)
        positive = [first, second] if case == 'positive' else [first] if case in ('natural', 'zero') else []
        require(expected['total'] == 100000 and expected['supported'] == (0 if case == 'zero' else 50000) and
                expected['candidates'] == positive, f'Неверный набор кандидатов в {case}: {expected}')
        name = f'cap_{case}.v2'
        with (output / name).open('xb') as stream:
            stream.write(saved)
        manifest['cases'][case] = dict(save=name, sha256=sha(saved), **expected)
    require(sha(source.read_bytes()) == manifest['source_sha256'], 'Исходный сейв изменился')
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf8')
    return manifest
