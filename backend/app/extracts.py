"""Check-scoped EGRN XML/ZIP ingestion. Structural validation is not ES verification."""
from datetime import date, datetime
import hashlib
from io import BytesIO
from pathlib import PurePath
import zipfile
import base64

from defusedxml.ElementTree import fromstring
from asn1crypto import cms, pem
from uuid import uuid4
from . import check_storage
from .import_official import parse_xml

MAX_FILE_BYTES = 32 * 1024 * 1024
ROOTS = {'extract_about_property', 'extract_base_params_land'}


def signature_times(data):
    """Read declared CMS signingTime only; does not validate signer or signature."""
    try:
        if pem.detect(data):
            _, _, data = pem.unarmor(data)
        elif not data.startswith(b'0'):
            data = base64.b64decode(data, validate=True)
        content = cms.ContentInfo.load(data)
        if content['content_type'].native != 'signed_data':
            return []
        values = []
        for signer in content['content']['signer_infos']:
            for attr in signer['signed_attrs']:
                if attr['type'].native == 'signing_time':
                    values.extend(_date(v.native.isoformat()) for v in attr['values'])
        return sorted(set(values))
    except (ValueError, TypeError, KeyError):
        return []


def _date(value):
    if not value:
        return None
    try:
        result = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
    except ValueError:
        try:
            result = datetime.strptime(value.strip(), '%d.%m.%Y')
        except ValueError:
            raise ValueError('Не удалось прочитать дату документа') from None
    if result.date() > date.today():
        raise ValueError('Дата документа находится в будущем')
    return result.date().isoformat() if len(value.strip()) == 10 else result.isoformat()


def parse_extract(raw, expected_number):
    if not raw or len(raw) > MAX_FILE_BYTES:
        raise ValueError('Нужен ZIP/XML размером не более 32 МБ')
    documents = []
    signatures = {}
    if zipfile.is_zipfile(BytesIO(raw)):
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            entries = [i for i in archive.infolist() if i.filename.lower().endswith('.xml')]
            if any(i.flag_bits & 1 for i in entries):
                raise ValueError('Зашифрованные ZIP не поддерживаются')
            if len(archive.infolist()) > 64 or len(entries) > 16 or sum(i.file_size for i in entries) > MAX_FILE_BYTES:
                raise ValueError('Распакованные XML превышают допустимый размер или число файлов')
            for entry in entries:
                documents.append((entry.filename, archive.read(entry)))
            for entry in archive.infolist():
                if entry.filename.lower().endswith(('.sig', '.p7s')) and entry.file_size <= 1024 * 1024 and not entry.flag_bits & 1:
                    signatures[entry.filename] = archive.read(entry)
    else:
        documents = [('document.xml', raw)]
    extracts = []
    for member, xml in documents:
        try:
            root = fromstring(xml)
        except Exception as exc:
            raise ValueError('Файл не является безопасным корректным XML') from exc
        for e in root.iter():
            e.tag = e.tag.split('}')[-1]
        if root.tag in ROOTS:
            extracts.append((member, xml, root))
    if len(extracts) != 1:
        raise ValueError('Нужна одна выписка ЕГРН об объекте недвижимости — земельном участке, а не КПТ или PDF')
    member, xml, root = extracts[0]
    records = root.findall('.//land_record')
    if len(records) != 1:
        raise ValueError('Выписка должна содержать один земельный участок')
    number = records[0].findtext('object/common_data/cad_number') or records[0].findtext('common_data/cad_number')
    if number != expected_number:
        raise ValueError(f'Для этой проверки нужна выписка по участку {expected_number}. В файле указан {number or "неизвестный номер"}. Прежний отчёт сохранён.')
    declared_xml_signing = _date(root.findtext('.//date_signature') or root.findtext('.//signing_date'))
    times = []
    for suffix in ('.sig', '.p7s'):
        for name in (member + suffix, str(PurePath(member).with_suffix(suffix))):
            if name in signatures:
                times.extend(signature_times(signatures[name]))
    times = sorted(set(times))
    # Do not collapse different signers/times into an invented single signing time.
    signed = times[0] if len(times) == 1 else (declared_xml_signing if not times else None)
    formed = _date(root.findtext('.//date_formation'))
    if not formed and not signed:
        raise ValueError('В XML не найдена дата документа; дату загрузки нельзя использовать вместо неё')
    document_date = (formed or signed)[:10]
    source = dict(document='Выписка из ЕГРН об объекте недвижимости', date=document_date,
        signed_at=signed, date_kind='formation' if formed else 'declared_signing',
        declared_xml_signing_at=declared_xml_signing, cms_signing_times=times,
        signing_date_source='cms_signed_attribute' if times else ('xml_declared' if declared_xml_signing else None),
        signature_status='not_verified', verification_status='document_checked', url=None, quote=None,
        member=member, document_type=root.tag, sha256=hashlib.sha256(raw).hexdigest())
    # Same field parser as the official public KPT import; no separate feature pipeline.
    observations = parse_xml(xml, source)
    return source, observations


def ingest(session, check, raw, filename):
    source, observations = parse_extract(raw, check.cadastral_number)
    state = check_storage.context(check)
    existing = next((d for d in state['documents'] if d['sha256'] == source['sha256']), None)
    if existing:
        return existing
    document_id = str(uuid4())
    uploaded_at = check_storage.save_original(check.id, document_id, raw)
    document = dict(id=document_id, filename=PurePath(filename or 'extract.xml').name[:200],
        sha256=source['sha256'], document_date=source['date'], signed_at=source['signed_at'],
        uploaded_at=uploaded_at, signature_status='not_verified',
        url=f'/api/checks/{check.id}/documents/{document_id}')
    state['documents'].append(document)
    for _, field, value, origin in observations:
        origin = dict(origin, document_id=document_id, uploaded_at=uploaded_at,
                      file=document['filename'], original_url=document['url'])
        state['observations'].append(dict(field=field, value=value, source=origin))
    check_storage.set_context(check, state)
    return document
