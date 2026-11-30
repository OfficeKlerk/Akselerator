"""Documentary API integration on SQLite; PostGIS tests remain in test_app.py."""
import os
os.environ.setdefault('DATABASE_URL', 'postgresql+psycopg://unused:unused@localhost/unused')
os.environ.setdefault('SECRET_KEY', 'documentary-tests-only-secret-key-32')
os.environ.setdefault('CELERY_EAGER', '1')

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import db, main, pipeline, nspd
from app.import_official import import_card, import_kpt


@pytest.fixture
def client(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    sessions = sessionmaker(engine, expire_on_commit=False)
    db.Base.metadata.create_all(engine)
    with sessions.begin() as session:
        import_card(session, Path(__file__).parents[1] / 'data/moscow-867.json')
    monkeypatch.setattr(db, 'Session', sessions)
    monkeypatch.setattr(pipeline, 'Session', sessions)
    monkeypatch.setattr(main, 'init_db', lambda: None)
    pipeline.celery_app.conf.task_always_eager = True
    def forbidden(*_):
        pytest.fail('Московский документальный путь не должен обращаться к НСПД')
    monkeypatch.setattr(nspd, 'fetch_parcel', forbidden)
    with TestClient(main.app) as c:
        r = c.post('/api/auth/register', json=dict(full_name='Тест Тестов', email=f'{uuid4().hex}@example.com',
            password=uuid4().hex, company=None, pd_consent=True))
        assert r.status_code == 201, r.text
        yield c
    engine.dispose()


def test_saved_perovo_and_search_share_storage(client):
    preview = client.get('/api/parcels', params=dict(cadastral_number='77:03:0006007:16'))
    assert preview.status_code == 200 and preview.json()['area_m2'] == 11167
    r = client.post('/api/checks', json=dict(cadastral_number='77:03:0006007:16', purpose='warehouse'))
    assert r.status_code == 202 and r.json()['status'] == 'queued'
    url = '/api/checks/' + r.json()['id']
    check = client.get(url).json()
    assert check['status'] == 'done', check
    report = check['report']
    assert report['parcel']['area_m2'] == 11167
    assert report['verdict'] == 'insufficient_data' and report['requires_review'] is True
    assert report['parcel']['geometry'] is None
    assert report['model_version'] is None
    assert report['risks'][0]['basis'][0]['article']
    with db.Session() as session:
        assert session.get(db.Check, check['id']).report == report
    assert client.get(url).json()['report'] == report
    assert client.get(url + '/report.pdf').content.startswith(b'%PDF')


def test_unknown_and_moscow_scope(client):
    number = '77:03:0006007:999999'
    assert client.get('/api/parcels', params=dict(cadastral_number=number)).json()['area_m2'] is None
    r = client.post('/api/checks', json=dict(cadastral_number=number, purpose='warehouse'))
    check = client.get('/api/checks/' + r.json()['id']).json()
    assert check['status'] == 'done' and check['report']['verdict'] == 'insufficient_data'
    assert check['report']['data_sources'] == []
    assert client.post('/api/checks', json=dict(cadastral_number='50:03:0006007:16', purpose='warehouse')).status_code == 422


def test_import_idempotence_and_conflicting_area(client, tmp_path):
    path = tmp_path / 'kpt.xml'
    path.write_text('<KPT><Parcel CadastralNumber="77:03:0006007:16"><Area><Area>11168</Area></Area></Parcel></KPT>')
    with db.Session.begin() as session:
        import_kpt(session, path, 'Тестовый КПТ', '2026-11-30')
    with db.Session() as session:
        count = len(session.scalars(select(db.Observation)).all())
    with db.Session.begin() as session:
        import_kpt(session, path, 'Тестовый КПТ', '2026-11-30')
    with db.Session() as session:
        assert len(session.scalars(select(db.Observation)).all()) == count
    p = client.get('/api/parcels', params=dict(cadastral_number='77:03:0006007:16')).json()
    assert p['area_m2'] is None
    assert {o['value'] for o in p['observations']['area_m2']} == {11167, 11168}
