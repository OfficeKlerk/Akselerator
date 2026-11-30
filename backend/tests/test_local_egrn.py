"""Only synthetic parser fixtures, never real training examples."""
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from app.local_egrn import prepare, validate_card
from app.remote_db import connection_url, probe

NUMBER = '77:03:0006007:16'


def kpt(area='11167'):
    return f'<KPT><Parcel CadastralNumber="{NUMBER}"><Area><Area>{area}</Area></Area></Parcel></KPT>'


def test_kpt_missing_and_conflict(tmp_path):
    path = tmp_path / 'kpt.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('first.xml', kpt())
        archive.writestr('second.xml', kpt('12000'))
    card, = prepare(path)
    assert card['facts']['area_m2']['state'] == 'conflict'
    assert len(card['facts']['area_m2']['observations']) == 2
    assert card['facts']['permitted_use']['state'] == 'missing'
    assert card['checks']['restrictions_intersection']['result'] is None
    assert card['labels']['verdict'] is None
    assert card['quarter_number'] == '77:03:0006007'
    assert len(card['sources']) == 2
    assert card['sources'][0]['date'] is None
    assert validate_card(json.loads(json.dumps(card))) == card
    card['facts']['area_m2']['state'] = 'present'
    with pytest.raises(ValueError):
        validate_card(card)


def test_extract_and_boundary(tmp_path):
    path = tmp_path / 'extract.xml'
    path.write_text(f'''<extract_about_property xmlns="urn:test">
    <details_statement><date_formation>2026-11-30</date_formation></details_statement>
    <land_record><object><common_data><cad_number>{NUMBER}</cad_number></common_data></object>
    <contours><contour><entity_spatial><sk_id>test-crs</sk_id>
    <ordinate><x>1</x><y>2</y></ordinate></entity_spatial></contour></contours>
    </land_record></extract_about_property>''')
    card, = prepare(path)
    assert card['facts']['boundary']['state'] == 'present'
    assert card['facts']['crs']['value'] == 'test-crs'
    assert card['sources'][0]['document_type'] == 'extract'
    assert card['sources'][0]['date'] == '2026-11-30'
    assert card['checks']['restrictions_intersection']['status'] == 'not_performed'


@pytest.mark.parametrize('content', ['<unknown/>', '<!DOCTYPE x><KPT/>', '%PDF-'])
def test_unsafe_unsupported(tmp_path, content):
    path = tmp_path / 'bad.xml'
    path.write_text(content)
    with pytest.raises(ValueError):
        prepare(path)


def test_cli_no_database_or_network(tmp_path):
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).parents[1]))
    env.pop('DATABASE_URL', None)
    env.pop('SECRET_KEY', None)
    command = [sys.executable, '-m', 'app.local_egrn']
    missing = subprocess.run(command + [str(tmp_path / 'absent.xml')], env=env, capture_output=True, text=True)
    assert missing.returncode == 2 and 'Файл не найден' in missing.stderr
    path = tmp_path / 'kpt.xml'
    path.write_text(kpt())
    result = subprocess.run(command + [str(path)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['facts']['area_m2']['value'] == 11167


def test_multiple_parcels_and_empty_contour(tmp_path):
    path = tmp_path / 'quarter.xml'
    path.write_text(f'''<KPT><Parcel CadastralNumber="{NUMBER}"><EntitySpatial EntSys="test"/></Parcel>
    <Parcel CadastralNumber="77:03:0006007:17"/>
    <Parcel CadastralNumber="50:03:0006007:18"/></KPT>''')
    original = path.read_bytes()
    cards = prepare(path)
    assert len(cards) == 2
    assert cards[0]['facts']['boundary']['state'] == 'missing'
    assert cards[0]['identifiers'][0]['article'] == 'Parcel[1]/@CadastralNumber'
    assert path.read_bytes() == original


def test_zip_without_xml(tmp_path):
    path = tmp_path / 'empty.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('signature.sig', 'technical fixture')
    with pytest.raises(ValueError, match='нет XML'):
        prepare(path)


@pytest.mark.parametrize('url', ['sqlite:///local.db', 'postgresql://u:p@localhost/db',
    'postgresql://u:p@127.0.0.1/db', 'postgresql://u:p@server/db?sslmode=disable'])
def test_remote_rejects_local_and_no_tls(url):
    with pytest.raises(ValueError):
        connection_url(url)


def test_remote_read_only_probe(monkeypatch):
    statements = []
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def execute(self, statement):
            statements.append(str(statement))
            return self
        def scalar_one(self): return 1
    class Engine:
        def connect(self): return Connection()
        def dispose(self): pass
    monkeypatch.setattr('app.remote_db.create_engine', lambda *a, **k: Engine())
    assert probe('postgresql://user:password@remote.example/db')
    assert statements == ['SET TRANSACTION READ ONLY', "SET LOCAL statement_timeout = '5s'", 'SELECT 1']
    assert connection_url('postgresql://u:p@remote.example/db').query['sslmode'] == 'verify-full'
