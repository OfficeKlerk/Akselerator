"""Technical fixtures only: not production parcel data or training labels."""
from datetime import date, timedelta
from io import BytesIO
import json
import zipfile

from fastapi.testclient import TestClient
from sqlalchemy import select

from test_official_api import client
from app import db, gar, evidence, check_storage
import pytest


@pytest.fixture(autouse=True)
def original_files(tmp_path, monkeypatch):
    monkeypatch.setenv('DOCUMENTS_DIR', str(tmp_path / 'originals'))
    monkeypatch.delenv('GAR_DATABASE_URL', raising=False)
from app.official import add_observation

NUMBER = '77:03:0006007:16'


def create(client, **kwargs):
    response = client.post('/api/checks', json=dict(cadastral_number=NUMBER, purpose='warehouse', **kwargs))
    assert response.status_code == 202, response.text
    return '/api/checks/' + response.json()['id']


def extract(number=NUMBER, day=None, signed=True):
    day = day or date.today().isoformat()
    return f'''<extract_about_property xmlns="urn:rosreestr:test">
    <details_statement><date_formation>{day}</date_formation></details_statement>
    {f'<date_signature>{day}T10:00:00+03:00</date_signature>' if signed else ''}
    <land_record><object><common_data><cad_number>{number}</cad_number></common_data></object>
    <params><area><value>11167</value></area><category><type><value>Тестовая категория</value></type></category>
    <permitted_use><permitted_use_established><by_document>Тестовый ВРИ</by_document></permitted_use_established></permitted_use></params>
    <contours><contour><entity_spatial><sk_id>Тестовая СК</sk_id></entity_spatial></contour></contours>
    </land_record></extract_about_property>'''.encode()


def upload(client, url, content, filename='extract.xml'):
    return client.post(url + '/documents', files={'file': (filename, content, 'application/octet-stream')})


def test_action_persists_and_right_extract_recomputes(client):
    url = create(client)
    before = client.get(url).json()
    assert before['next_action']['type'] == 'upload_egrn_extract'
    assert client.get(url).json()['next_action'] == before['next_action']
    result = upload(client, url, extract())
    assert result.status_code == 200, result.text
    after = result.json()
    assert after['id'] == before['id'] and after['next_action'] is None
    assert after['report']['parcel']['permitted_use'] == 'Тестовый ВРИ'
    assert after['report']['model_status'] == 'model_not_ready'
    assert after['report']['required_documents']  # EGRN does not replace Moscow documents.
    assert after['report']['verdict'] == 'insufficient_data'
    with db.Session() as session:
        doc = check_storage.context(session.get(db.Check, after['id']))['documents'][0]
        assert check_storage.read_original(after['id'], doc['id']) == extract()
        assert doc['signed_at'].startswith(date.today().isoformat())
        assert doc['uploaded_at'] and doc['document_date'] == date.today().isoformat()
    assert client.get(url).json()['next_action'] is None
    assert client.get(url + '/report.pdf').content.startswith(b'%PDF')


def test_mismatch_and_invalid_file_do_not_mutate(client):
    url = create(client)
    before = client.get(url).json()['report']
    for raw in (extract('77:03:0006007:9999'), b'<extract_cadastral_plan_territory/>', b'%PDF-',
                b'<!DOCTYPE x [<!ENTITY a "bad">]><extract_about_property/>',
                extract(day='2099-01-01'), extract().replace(date.today().isoformat().encode(), b'bad')):
        response = upload(client, url, raw)
        assert response.status_code == 422, response.text
        assert client.get(url).json()['report'] == before
    with db.Session() as session:
        assert check_storage.context(session.get(db.Check, url.rsplit('/', 1)[1]))['documents'] == []


def test_private_original_and_features_do_not_leak(client):
    url = create(client)
    response = upload(client, url, extract())
    assert response.status_code == 200
    source = response.json()['report']['parcel']['observations']['permitted_use'][0]['source']
    assert client.get(source['original_url']).content == extract()
    # Even another check of the same user and same parcel must not see the file.
    other_url = create(client)
    assert client.get(other_url).json()['next_action'] is not None
    assert client.get(other_url + '/documents/' + source['document_id']).status_code == 404
    assert client.get('/api/parcels', params={'cadastral_number': NUMBER}).json()['permitted_use'] is None
    # Another user's document and check access must both be denied.
    from app.main import app
    with TestClient(app) as stranger:
        response = stranger.post('/api/auth/register', json=dict(full_name='Другой Тест',
            email='other-doc-test@example.com', password='document-test-password', pd_consent=True, company=None))
        assert response.status_code == 201
        assert stranger.get(url).status_code == 404
        assert stranger.get(source['original_url']).status_code == 404
        assert upload(stranger, url, extract()).status_code == 404


def test_zip_idempotence_and_unknown_signing_date(client):
    url = create(client)
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('extract.xml', extract(signed=False))
        archive.writestr('extract.xml.sig', b'test-not-a-real-signature')
    for _ in range(2):
        response = upload(client, url, buffer.getvalue(), 'extract.zip')
        assert response.status_code == 200, response.text
    with db.Session() as session:
        state = check_storage.context(session.get(db.Check, url.rsplit('/', 1)[1]))
        documents = state['documents']
        assert len(documents) == 1 and documents[0]['signed_at'] is None
        source = state['observations'][0]['source']
        assert source['signature_status'] == 'not_verified'


def test_freshness_per_check_and_no_useless_egrn_request(client):
    url = create(client, freshness_days={'permitted_use': 10})
    raw = extract(day=(date.today() - timedelta(days=15)).isoformat())
    response = upload(client, url, raw)
    assert response.status_code == 200
    assert response.json()['next_action']['fields'] == ['permitted_use']
    assert response.json()['report']['freshness_days']['permitted_use'] == 10
    assert client.get(url).json()['next_action'] is not None
    assert client.post('/api/checks', json=dict(cadastral_number=NUMBER, purpose='warehouse', freshness_days={'unknown': 9})).status_code == 422
    with db.Session.begin() as session:
        source = dict(document='Техническая фикстура городского документа', date=date.today().isoformat(),
                      article='Тест', verification_status='verified', url=None)
        for field in ('city_rules', 'restrictions', 'krt_stage'):
            add_observation(session, NUMBER, field, 'Тестовые сведения', source)
    ready = create(client)
    response = upload(client, ready, extract())
    assert response.json()['next_action'] is None
    assert response.json()['report']['verdict'] == 'conditional', response.json()['report']['review_reasons']


def test_address_zero_one_many_and_exact_numeric_match(client, monkeypatch):
    source = dict(document='Техническая фикстура ГАР', date=date.today().isoformat(), url=gar.SOURCE_URL, parameter_id='1')
    rows = [dict(gar_id=str(n), address=address, cadastral_number=f'77:99:0000001:{n + 1}', source=source)
            for n, address in enumerate(('г Москва, ул Тестовая, земельный участок 16', 'г Москва, ул Тестовая, земельный участок 160'))]
    class Access:
        def search(self, query):
            tokens = set(gar.normalize(query).split())
            return [r for r in rows if tokens.issubset(set(gar.normalize(r['address']).split()))]
    monkeypatch.setattr(gar, 'access', lambda: Access())
    assert len(client.get('/api/parcels/search', params={'address': 'Москва Тестовая'}).json()['candidates']) == 2
    assert len(client.get('/api/parcels/search', params={'address': 'Москва Тестовая 16'}).json()['candidates']) == 1
    assert client.get('/api/parcels/search', params={'address': 'Неизвестная'}).json()['candidates'] == []


def test_sufficient_existing_official_data_opens_without_upload(client):
    from app.import_official import parse_xml
    source = dict(document='Техническая фикстура официальных сведений', date=date.today().isoformat(),
                  article='Тест', verification_status='document_checked', url=None)
    with db.Session.begin() as session:
        for number, field, value, origin in parse_xml(extract(), source):
            add_observation(session, number, field, value, origin)
        for field in ('city_rules', 'restrictions', 'krt_stage'):
            add_observation(session, NUMBER, field, 'Тестовые сведения', source)
    url = create(client)
    check = client.get(url).json()
    assert check['status'] == 'done' and check['next_action'] is None
    assert check['report']['verdict'] == 'conditional'
    assert check['documents'] == []


def test_gar_access_is_read_only_and_requires_no_schema(monkeypatch):
    calls = []
    source = dict(document='ГАР', date=date.today().isoformat(), parameter_id='1')
    row = dict(object_id='1', address='г Москва, ул Тестовая, земельный участок 16',
               cadastral_number=NUMBER, source=source)
    class Result:
        def mappings(self): return self
        def all(self): return [row, dict(row, address='Адрес-синоним')]
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, statement, parameters=None):
            calls.append((str(statement), parameters))
            return Result()
    class Engine:
        def connect(self): return Connection()
    access = gar.GarAccess(Engine(), 'existing_schema.existing_gar')
    assert len(access.search('Москва Тестовая 16')) == 1
    assert calls[0][0] == 'SET TRANSACTION READ ONLY'
    sql, params = calls[-1]
    assert sql.startswith('SELECT') and "object_type = 'STEAD'" in sql
    assert 'is_active = true' in sql and 'is_actual = true' in sql
    assert 'Москва' not in sql and params['token2'] == '% 16 %'
    assert not any('CREATE ' in statement or 'INSERT ' in statement for statement, _ in calls)
    monkeypatch.delenv('GAR_DATABASE_URL', raising=False)
    assert gar.GarAccess().search('Москва') == []
    assert set(db.Base.metadata.tables) == {'users', 'checks', 'official_observations', 'official_documents'}


def test_startup_only_checks_existing_connection(monkeypatch):
    calls = []
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, sql): calls.append(str(sql))
    class Engine:
        class dialect:
            name = 'postgresql'
        def connect(self): return Connection()
    monkeypatch.setattr(db, 'engine', Engine())
    db.init_db()
    assert calls == ['SELECT 1']


def test_declared_cms_signing_time_is_not_upload_time_or_signature_verification(client):
    from asn1crypto import cms, x509
    from datetime import datetime, timezone
    signed = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=1)
    content = cms.ContentInfo({'content_type': 'signed_data', 'content': {
        'version': 'v1', 'digest_algorithms': [{'algorithm': 'sha256'}],
        'encap_content_info': {'content_type': 'data'},
        'signer_infos': [{'version': 'v1', 'sid': {'issuer_and_serial_number': {
            'issuer': x509.Name.build({'common_name': 'Technical fixture'}), 'serial_number': 1}},
            'digest_algorithm': {'algorithm': 'sha256'},
            'signed_attrs': [{'type': 'signing_time', 'values': [cms.Time({'utc_time': signed})]}],
            'signature_algorithm': {'algorithm': 'sha256_rsa'}, 'signature': b'not-a-valid-signature'}]}})
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('extract.xml', extract(signed=False))
        archive.writestr('extract.xml.sig', content.dump())
    url = create(client)
    response = upload(client, url, buffer.getvalue(), 'extract.zip')
    assert response.status_code == 200, response.text
    document = response.json()['documents'][0]
    assert document['signed_at'] == signed.isoformat()
    assert document['signature_status'] == 'not_verified'
    assert document['signed_at'][:10] != document['uploaded_at'][:10]
