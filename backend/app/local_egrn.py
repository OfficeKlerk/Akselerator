"""Offline ZIP/XML intake. Never connects to a database or external sources."""
import argparse
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import zipfile

from defusedxml.ElementTree import fromstring
from .import_official import parse_xml

LIMIT = 100_000_000
FIELDS = ('area_m2', 'land_category', 'permitted_use', 'boundary', 'crs',
          'territorial_zone', 'restrictions')
EXTRACT_ROOTS = {'extract_about_property', 'extract_base_params_land'}
KPT_ROOTS = {'extract_cadastral_plan_territory', 'KVZUKPT', 'KPT'}


def _xml_files(raw, filename):
    if zipfile.is_zipfile(BytesIO(raw)):
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            xmls = [e for e in entries if e.filename.lower().endswith('.xml')]
            if len(entries) > 512 or sum(e.file_size for e in entries) > LIMIT:
                raise ValueError('ZIP превышает лимит: 512 файлов / 100 МБ после распаковки')
            if any(e.flag_bits & 1 for e in entries):
                raise ValueError('Зашифрованный ZIP не поддерживается')
            if not xmls:
                raise ValueError('В ZIP нет XML')
            return [(e.filename, archive.read(e)) for e in xmls]
    if Path(filename).suffix.lower() != '.xml':
        raise ValueError('Неподдерживаемый формат: нужен ZIP или XML')
    return [(Path(filename).name, raw)]


def _fact(observations):
    values = []
    for observation in observations:
        if observation['value'] is not None and observation['value'] not in values:
            values.append(observation['value'])
    state = 'missing' if not values else ('present' if len(values) == 1 else 'conflict')
    return dict(state=state, value=values[0] if len(values) == 1 else None,
                observations=observations)


def validate_card(card):
    """Validate versioned shape offline, without a schema resolver/network."""
    from jsonschema import Draft202012Validator
    schema = json.loads((Path(__file__).parent.parent / 'data/local-card.schema.json').read_text())
    Draft202012Validator(schema).validate(card)
    if card['quarter_number'] != card['cadastral_number'].rsplit(':', 1)[0]:
        raise ValueError('Квартал не соответствует номеру участка')
    source_ids = {source['id'] for source in card['sources']}
    if len(source_ids) != len(card['sources']):
        raise ValueError('Повторяется идентификатор источника')
    all_observations = card['identifiers'] + [o for fact in card['facts'].values()
                                            for o in fact['observations']]
    if any(o['source_id'] not in source_ids for o in all_observations):
        raise ValueError('Наблюдение ссылается на отсутствующий источник')
    for field in FIELDS:
        if card['facts'][field] != _fact(card['facts'][field]['observations']):
            raise ValueError(f'Несогласованное состояние факта: {field}')
    expected = {f: card['facts'][f]['state'] for f in FIELDS
                if card['facts'][f]['state'] != 'present'}
    if card['completeness'] != expected:
        raise ValueError('Список пробелов не соответствует фактам')
    return card


def prepare(path, received_at=None):
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError(f'Файл не найден: {path}')
    if path.stat().st_size > LIMIT:
        raise ValueError('Исходный файл превышает 100 МБ')
    raw = path.read_bytes()
    received_at = received_at or datetime.now(timezone.utc).isoformat()
    digest = hashlib.sha256(raw).hexdigest()
    cards, documents, identifiers = {}, [], {}
    for member, xml in _xml_files(raw, path.name):
        try:
            root = fromstring(xml)
        except Exception as exc:
            raise ValueError(f'{member}: некорректный или небезопасный XML') from exc
        for node in root.iter():
            node.tag = node.tag.split('}')[-1]
        if root.tag in EXTRACT_ROOTS:
            kind = 'extract'
            if len(root.findall('.//land_record')) != 1:
                raise ValueError(f'{member}: выписка должна содержать один участок')
        elif root.tag in KPT_ROOTS:
            kind = 'kpt'
        else:
            raise ValueError(f'{member}: неподдерживаемый корень {root.tag}; нужна адаптация по оригиналу')
        def first(*paths):
            return next((root.findtext(p).strip() for p in paths
                         if root.findtext(p) and root.findtext(p).strip()), None)
        source = dict(document='Выписка ЕГРН' if kind == 'extract' else 'КПТ',
                      document_number=first('.//details_statement/registration_number',
                                            './/Details/Number'),
                      date=first('.//details_statement/date_formation', './/Details/Date'),
                      file=str(path), member=member, sha256=digest,
                      received_at=received_at, signature_status='not_verified')
        source_id = str(len(documents))
        documents.append(dict(id=source_id, document_type=kind, root=root.tag,
                              zone_record_count=sum(n.tag in ('zone_record', 'territorial_zone',
                                                   'territorial_zone_record') for n in root.iter()),
                              **source))
        observations = parse_xml(xml, source)
        for number, field, value, origin in observations:
            if not re.fullmatch(r'77:\d{2}:\d{6,7}:\d{1,7}', number):
                continue
            if number not in cards:
                cards[number] = {f: [] for f in FIELDS}
            evidence = dict(source_id=source_id, article=origin['article'])
            if field == 'cadastral_number':
                identifiers.setdefault(number, []).append(dict(value=number, **evidence))
            elif field in FIELDS:
                cards[number][field].append(dict(value=value, **evidence))
            elif field == 'official_boundary':
                # Keep raw official contour, not invented WGS84 geometry.
                # An empty contour container is not a confirmed boundary.
                contour = fromstring(value['xml'])
                coordinates = any(n.tag.split('}')[-1].lower() == 'ordinate'
                                  and ((n.get('X') is not None and n.get('Y') is not None)
                                       or (n.findtext('x') is not None and n.findtext('y') is not None))
                                  for n in contour.iter())
                cards[number]['boundary'].append(dict(value=value['xml'] if coordinates else None,
                                                      **evidence))
                cards[number]['crs'].append(dict(value=value.get('crs'), **evidence))
    result = []
    for number, observations in sorted(cards.items()):
        facts = {field: _fact(values) for field, values in observations.items()}
        relevant_ids = {o['source_id'] for values in observations.values() for o in values}
        relevant_ids.update(o['source_id'] for o in identifiers[number])
        sources = [d for d in documents if d['id'] in relevant_ids]
        card = dict(schema_version='local-intake/1.0.0', cadastral_number=number,
                    quarter_number=number.rsplit(':', 1)[0], purpose='warehouse', facts=facts,
                    identifiers=identifiers[number],
                    sources=sources,
                    checks=dict(warehouse_pzz=dict(status='not_performed', result=None,
                                reasons=['Не установлены применимый регламент ПЗЗ и его основания']),
                                restrictions_intersection=dict(status='not_performed', result=None,
                                reasons=['Нужны оба официальных контура, сопоставимые СК и расчёт'])),
                    completeness={f: fact['state'] for f, fact in facts.items() if fact['state'] != 'present'},
                    diagnostics=['Структурный разбор не подтверждает ЭП и юридическую применимость.',
                                 'Территориальная зона и ограничения не извлекаются этой версией: нужна сверка оригинала.']
                                + ['Не найдены дата или номер документа: ' + d['member']
                                   for d in sources if not d['date'] or not d['document_number']],
                    labels=dict(status='draft', verdict=None, requires_review=None,
                                review_reasons=None, basis=[]))
        result.append(validate_card(card))
    if not result:
        raise ValueError('В поддерживаемой структуре не найдены московские участки')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path, help='Исходный ZIP/XML; оригинал не изменяется')
    args = parser.parse_args()
    try:
        cards = prepare(args.path)
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        parser.exit(2, f'Ошибка: {exc}\n')
    # stdout is JSONL, allowing the owner to select a private local output path.
    for card in cards:
        print(json.dumps(card, ensure_ascii=False))


if __name__ == '__main__':
    main()
