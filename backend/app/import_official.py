"""Import documentary JSON or Rosreestr KPT ZIP/XML without replacing evidence."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import zipfile
import xml.etree.ElementTree as ET

from .official import add_observation


def store_document(session, path):
    from .db import OfficialDocument
    if path.stat().st_size > 100_000_000:
        raise ValueError('Документ превышает 100 МБ')
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if session.get(OfficialDocument, digest) is None:
        session.add(OfficialDocument(sha256=digest, filename=path.name, content=content))
        session.flush()
    return digest


def import_card(session, path):
    card = json.loads(path.read_text(encoding='utf-8'))
    if card['schema_version'] != '1.0.0':
        raise ValueError('Неизвестная версия карточки')
    if not card['cadastral_number'].startswith('77:'):
        raise ValueError('Пилот ограничен Москвой')
    digest = store_document(session, path)
    for observation in card['observations']:
        source = dict(card['source'], article=observation['article'],
                      file=path.name, sha256=digest)
        add_observation(session, card['cadastral_number'], observation['field'], observation['value'], source)


def parse_xml(data, source):
    # ElementTree does not fetch external entities. Reject DTD explicitly.
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ValueError('DTD / ENTITY не поддерживаются')
    root = ET.fromstring(data)
    for node in root.iter():
        node.tag = node.tag.split('}')[-1]
    result = []
    # KPT v10 (Parcel) and extract_cadastral_plan_territory (land_record).
    records = [e for e in root.iter() if e.tag in ('land_record', 'Parcel')]
    for index, record in enumerate(records, 1):
        def value(*paths):
            for path in paths:
                e = record.find(path)
                if e is not None and e.text and e.text.strip():
                    return e.text.strip(), path
            return None, None

        number, number_path = value('object/common_data/cad_number', 'common_data/cad_number')
        number = number or record.get('CadastralNumber')
        if not number or not re.fullmatch(r'77:\d{2}:\d{6,7}:\d{1,7}', number):
            continue
        fields = {'cadastral_number': (number, number_path or '@CadastralNumber'),
                  'area_m2': value('params/area/value', 'Area/Area'),
                  'land_category': value('params/category/type/value', 'Category'),
                  'permitted_use': value('params/permitted_use/permitted_use_established/by_document',
                                         'params/permitted_use/permitted_use_established/land_use',
                                         'Utilization/ByDoc', 'Utilization/Utilization')}
        # Older KPT stores utilization as attributes, retain codes verbatim.
        utilization = record.find('Utilization')
        if not fields['permitted_use'][0] and utilization is not None:
            fields['permitted_use'] = (utilization.get('ByDoc') or utilization.get('Utilization'), 'Utilization/@ByDoc|@Utilization')
        for field, (v, path) in fields.items():
            if field == 'area_m2' and v is not None:
                import math
                v = float(v.replace(',', '.'))
                if not math.isfinite(v) or v <= 0:
                    raise ValueError('Площадь должна быть положительной')
            result.append((number, field, v, dict(source, article=f'{record.tag}[{index}]/{path or field}')))
        contours = record.find('contours')
        if contours is None:
            contours = record.find('EntitySpatial')
        # Store original official coordinates and CRS together. Do not label local
        # cadastral X/Y as WGS84 or draw fictitious geometry on the map.
        if contours is not None:
            result.append((number, 'official_boundary', {'xml': ET.tostring(contours, encoding='unicode'),
                'crs': contours.get('EntSys') or contours.findtext('.//sk_id')},
                dict(source, article=f'{record.tag}[{index}]/{contours.tag}')))
    if not result:
        raise ValueError('Не найдены московские участки в поддерживаемом формате КПТ; импорт отменён')
    return result


def import_kpt(session, path, document, date):
    digest = store_document(session, path)
    raw = path.read_bytes()
    source = dict(document=document, date=date, url=None, quote=None,
                  file=path.name, sha256=digest)
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            files = [i for i in archive.infolist() if i.filename.lower().endswith('.xml')]
            if sum(i.file_size for i in files) > 100_000_000:
                raise ValueError('Распакованный XML превышает 100 МБ')
            observations = [o for item in files for o in parse_xml(archive.read(item), dict(source, member=item.filename))]
    else:
        if len(raw) > 100_000_000:
            raise ValueError('XML превышает 100 МБ')
        observations = parse_xml(raw, source)
    if not observations:
        raise ValueError('В ZIP нет XML')
    for number, field, value, evidence in observations:
        add_observation(session, number, field, value, evidence)
        session.flush()
    return len(observations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path)
    parser.add_argument('--document', required=True)
    parser.add_argument('--date', required=True, help='Дата документа YYYY-MM-DD, не дата импорта')
    args = parser.parse_args()
    from datetime import date
    date.fromisoformat(args.date)
    from .db import Session, init_db
    init_db()
    with Session.begin() as session:
        print(f'Сохранено наблюдений: {import_kpt(session, args.path, args.document, args.date)}')


if __name__ == '__main__':
    main()
