"""Независимый побайтовый аудит миграции страновых областей; игровых файлов не меняет."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re


SERVICE_SCOPES = {b'AND', b'OR', b'NOT', b'THIS', b'FROM', b'FROMFROM', b'ROOT'}
ID_LISTS = {'events': ('events_id_list.txt', b'All ids given below.'),
            'decisions': ('decisions_id_list.txt', b'All ids are printed below.')}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class Token:
    raw: bytes
    start: int
    end: int

    @property
    def quoted(self):
        return self.raw.startswith(b'"')

    @property
    def value(self):
        return self.raw[1:-1] if self.quoted else self.raw


@dataclass
class Node:
    key: Token
    value: Token | None = None
    children: list | None = None


def tokenize(raw):
    """Позиции в исходных байтах; кавычки внутри комментариев не являются токенами."""
    position, length = 0, len(raw)
    while position < length:
        byte = raw[position]
        if byte in b' \t\r\n\v\f':
            position += 1
            continue
        if byte == 35:
            while position < length and raw[position] not in b'\r\n':
                position += 1
            continue
        start = position
        position += 1
        if byte == 34:
            while position < length:
                if raw[position] == 92:
                    position += 2
                elif raw[position] == 34:
                    position += 1
                    break
                else:
                    position += 1
            else:
                raise ValueError(f'Байт {start}: незакрытая строка')
            if position > length:
                raise ValueError(f'Байт {start}: незакрытая строка')
        elif byte not in b'{}=':
            while position < length and raw[position] not in b' \t\r\n\v\f{}="#':
                position += 1
        yield Token(raw[start:position], start, position)


def parse(raw):
    tokens, position = list(tokenize(raw)), 0

    def sequence(nested=False):
        nonlocal position
        result = []
        while position < len(tokens):
            key = tokens[position]
            position += 1
            if key.raw == b'}':
                if not nested:
                    raise ValueError(f'Байт {key.start}: лишняя закрывающая скобка')
                return result
            if key.raw in (b'{', b'='):
                raise ValueError(f'Байт {key.start}: отсутствует имя поля')
            node = Node(key)
            result.append(node)
            if position == len(tokens) or tokens[position].raw != b'=':
                continue  # Числа и идентификаторы в списках без присваивания.
            position += 1
            if position == len(tokens):
                raise ValueError(f'Байт {key.start}: отсутствует значение')
            value = tokens[position]
            position += 1
            if value.raw == b'{':
                node.children = sequence(True)
            elif value.raw in (b'}', b'='):
                raise ValueError(f'Байт {value.start}: неверное значение поля')
            else:
                node.value = value
        if nested:
            raise ValueError('Конец файла: незакрытый блок')
        return result

    return sequence()


def country_tags(root):
    tags = set()
    for node in parse((Path(root) / 'common/countries.txt').read_bytes()):
        tag = node.key.value
        if tag == b'dynamic_tags':
            continue
        if not re.fullmatch(rb'[A-Z][A-Z0-9]{2}', tag) or node.value is None or node.children is not None:
            raise ValueError(f'Неизвестная запись реестра стран у байта {node.key.start}')
        if tag in tags:
            raise ValueError('Повторный тэг в реестре: ' + tag.decode('ascii'))
        tags.add(tag)
    if not tags:
        raise ValueError('Пустой реестр стран')
    return tags


def script_files(root):
    root = Path(root)
    result = {}
    for directory in ('events', 'decisions'):
        if not (root / directory).is_dir():
            raise ValueError('Нет активного каталога: ' + str(root / directory))
        for path in sorted((root / directory).glob('*.txt')):
            result[path.relative_to(root).as_posix()] = path
    return result


def inspect(raw, tags, kind):
    roots = parse(raw)
    scopes, events, decisions = [], [], []

    def walk(nodes):
        for node in nodes:
            if node.children is None:
                continue
            if node.key.value in tags and node.key.value not in SERVICE_SCOPES:
                scopes.append(node.key)
            walk(node.children)

    for root in roots:
        if kind == 'events':
            if root.key.value not in (b'country_event', b'province_event') or root.children is None:
                raise ValueError(f'Байт {root.key.start}: неизвестный корень события')
            fields = [node for node in root.children if node.key.value == b'id']
            if len(fields) != 1 or fields[0].value is None or not re.fullmatch(rb'\d+', fields[0].value.value):
                raise ValueError(f'Байт {root.key.start}: нужен единственный числовой ID события')
            events.append((int(fields[0].value.value), root.key.start))
            walk(root.children)
        elif kind == 'decisions':
            if root.key.value != b'political_decisions' or root.children is None:
                raise ValueError(f'Байт {root.key.start}: неизвестный корень решений')
            for decision in root.children:
                if decision.children is None:
                    raise ValueError(f'Байт {decision.key.start}: решение без блока')
                decisions.append((decision.key.value.decode('cp1251'), decision.key.start))
                # Ключ решения, даже PRU/PHI/D01, не является страновой областью.
                walk(decision.children)
        else:
            raise ValueError('Неизвестный вид скрипта: ' + kind)
    return dict(scopes=scopes, events=events, decisions=decisions)


def unquoted_scopes(root):
    """Полный активный набор; по одному сообщению на файл, включая пустые блоки."""
    tags, errors, count, total = country_tags(root), [], 0, 0
    files = script_files(root)
    for name, path in files.items():
        try:
            data = inspect(path.read_bytes(), tags, name.split('/')[0])
            total += len(data['scopes'])
            bare = [token for token in data['scopes'] if not token.quoted]
            count += len(bare)
            if bare:
                samples = ', '.join(f'{t.value.decode("ascii")}@{t.start}' for t in bare[:5])
                errors.append(f'{name}: страновые блоки без кавычек: {len(bare)}; {samples}')
        except ValueError as error:
            errors.append(f'{name}: {error}')
    return dict(ok=not errors, errors=errors, files=len(files), country_tags=len(tags), country_scopes=total,
                unquoted_country_scopes=count)


def compare_file(before, after, tags, kind):
    old, new = inspect(before, tags, kind), inspect(after, tags, kind)
    errors, removed = [], []
    old_scopes, new_scopes = old['scopes'], new['scopes']
    if [t.value for t in old_scopes] != [t.value for t in new_scopes]:
        errors.append('Изменились порядок или состав именованных страновых блоков')
    else:
        for original, current in zip(old_scopes, new_scopes):
            if not current.quoted:
                errors.append(f'Байт {current.start}: страновой блок {current.value.decode("ascii")} без кавычек')
            if original.quoted and not current.quoted:
                errors.append(f'Байт {current.start}: удалены исходные кавычки')
            if current.quoted and not original.quoted:
                removed.extend((current.start, current.end - 1))
    chunks, previous = [], 0
    for offset in sorted(removed):
        if after[offset:offset + 1] != b'"':
            raise ValueError('Внутренняя ошибка позиции новых кавычек')
        chunks.append(after[previous:offset]); previous = offset + 1
    chunks.append(after[previous:])
    restored = b''.join(chunks)
    if restored != before:
        errors.append('Удаление только новых кавычек не восстановило исходные байты')
    for key in ('events', 'decisions'):
        if [value for value, _ in old[key]] != [value for value, _ in new[key]]:
            errors.append('Изменились идентификаторы или их порядок: ' + key)
    return dict(ok=not errors, errors=errors, baseline_sha256=sha(before), candidate_sha256=sha(after),
                changed=before != after, added_quote_pairs=len(removed) // 2,
                country_scopes=len(new_scopes), unquoted_country_scopes=sum(not t.quoted for t in new_scopes),
                restored_sha256=sha(restored), byte_restored=restored == before), old, new


def check_ids(root, extracted):
    results, errors = {}, []
    for kind, (name, heading) in ID_LISTS.items():
        raw = (Path(root) / name).read_bytes()
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if not lines or lines[0] != heading:
            raise ValueError('Неизвестный заголовок ' + name)
        values = [int(line) if kind == 'events' else line.decode('cp1251') for line in lines[1:]]
        if Counter(values) != Counter(extracted[kind]):
            errors.append(name + ': список отличается от фактических определений')
        if values != sorted(values):
            errors.append(name + ': список не отсортирован')
        if len(values) != len(set(values)):
            errors.append(name + ': повторные идентификаторы')
        results[name] = dict(sha256=sha(raw), count=len(values))
    return results, errors


def audit(baseline, candidate):
    baseline, candidate = Path(baseline).resolve(), Path(candidate).resolve()
    result = dict(schema=1, ok=False, complete=False, baseline=str(baseline), candidate=str(candidate),
                  audit_source_sha256=sha(Path(__file__).read_bytes()),
                  coverage='Все активные events/*.txt и decisions/*.txt; статический аудит, без исполнения игры.',
                  errors=[], files={}, id_lists={})
    try:
        old_tags, new_tags = country_tags(baseline), country_tags(candidate)
        if old_tags != new_tags:
            result['errors'].append('Изменился реестр тэгов стран')
        result['registry'] = dict(tags=len(new_tags), baseline_sha256=sha((baseline / 'common/countries.txt').read_bytes()),
                                  candidate_sha256=sha((candidate / 'common/countries.txt').read_bytes()))
        if result['registry']['baseline_sha256'] != result['registry']['candidate_sha256']:
            result['errors'].append('Изменились исходные байты реестра стран')
        old_files, new_files = script_files(baseline), script_files(candidate)
        if set(old_files) != set(new_files):
            result['errors'].append('Изменился набор активных скриптов')
            result['added_files'], result['removed_files'] = sorted(set(new_files) - set(old_files)), sorted(set(old_files) - set(new_files))
        extracted = {side: {'events': [], 'decisions': []} for side in ('baseline', 'candidate')}
        locations = {side: {'events': {}, 'decisions': {}} for side in extracted}
        for name in sorted(set(old_files) | set(new_files)):
            if name not in old_files or name not in new_files:
                continue
            try:
                record, before, after = compare_file(old_files[name].read_bytes(), new_files[name].read_bytes(), new_tags, name.split('/')[0])
                result['files'][name] = record
                result['errors'].extend(f'{name}: {error}' for error in record['errors'])
                for side, data in (('baseline', before), ('candidate', after)):
                    for kind in ('events', 'decisions'):
                        for value, offset in data[kind]:
                            extracted[side][kind].append(value)
                            location = f'{name}@{offset}'
                            previous = locations[side][kind].get(value)
                            if previous:
                                result['errors'].append(f'{side}: повторный {kind} {value}: {previous}; {location}')
                            locations[side][kind][value] = location
            except ValueError as error:
                result['errors'].append(f'{name}: {error}')
        for side, root in (('baseline', baseline), ('candidate', candidate)):
            result['id_lists'][side], errors = check_ids(root, extracted[side])
            result['errors'].extend(side + ': ' + error for error in errors)
        for name, _ in ID_LISTS.values():
            if (baseline / name).read_bytes() != (candidate / name).read_bytes():
                result['errors'].append(name + ': изменились байты списка ID')
        result['statistics'] = dict(files=len(new_files), changed_files=sum(r['changed'] for r in result['files'].values()),
                                    added_quote_pairs=sum(r['added_quote_pairs'] for r in result['files'].values()),
                                    country_scopes=sum(r['country_scopes'] for r in result['files'].values()),
                                    unquoted_country_scopes=sum(r['unquoted_country_scopes'] for r in result['files'].values()),
                                    events=len(extracted['candidate']['events']), decisions=len(extracted['candidate']['decisions']))
        result.update(complete=True, ok=not result['errors'])
    except (OSError, ValueError) as error:
        result['errors'].append(str(error))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', required=True, type=Path)
    parser.add_argument('--candidate', required=True, type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = audit(args.baseline, args.candidate)
    encoded = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        # Не перезаписывать даже прежний отчёт при случайном повторе команды.
        with args.output.open('x', encoding='utf-8') as stream:
            stream.write(encoded)
        print(json.dumps({key: value for key, value in result.items() if key != 'files'}, ensure_ascii=False))
    else:
        print(encoded)
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
