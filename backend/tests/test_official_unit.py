"""Parser and documentary decision tests, runnable without PostgreSQL/NSPD."""
import json
from pathlib import Path
import zipfile

import pytest

from app import official
from app.import_official import parse_xml, import_kpt

NUMBER = '77:03:0006007:16'
SOURCE = dict(document='КПТ', date='2026-11-30', file='test.xml')


def test_new_kpt_namespaces_and_missing_values():
    xml = b'''<root xmlns="urn:rosreestr"><land_record><object><common_data>
    <cad_number>77:03:0006007:16</cad_number></common_data></object><params>
    <area><value>11167</value></area></params></land_record></root>'''
    rows = parse_xml(xml, SOURCE)
    assert len(rows) == 4
    assert rows[1][2] == 11167
    assert rows[2][2] is None and rows[3][2] is None
    assert rows[1][3]['article'] == 'land_record[1]/params/area/value'


def test_old_kpt_preserves_local_boundary_and_vri():
    xml = b'''<KPT><Parcel CadastralNumber="77:03:0006007:16"><Area><Area>11167</Area></Area>
    <Category>003002000000</Category><Utilization ByDoc="Warehouse"/>
    <EntitySpatial EntSys="MSK-77"><SpatialElement><SpelementUnit><Ordinate X="1" Y="2"/>
    </SpelementUnit></SpatialElement></EntitySpatial></Parcel></KPT>'''
    rows = parse_xml(xml, SOURCE)
    assert rows[3][2] == 'Warehouse'
    assert rows[4][1] == 'official_boundary'
    assert rows[4][2]['crs'] == 'MSK-77'
    assert 'geometry' not in [r[1] for r in rows]


@pytest.mark.parametrize('xml', [b'<unknown/>', b'<!DOCTYPE x><x/>',
    b'<KPT><Parcel CadastralNumber="50:03:0006007:16"/></KPT>',
    b'<KPT><Parcel CadastralNumber="77:03:0006007:16"><Area><Area>NaN</Area></Area></Parcel></KPT>'])
def test_reject_unsupported_or_unsafe_xml(xml):
    with pytest.raises(ValueError):
        parse_xml(xml, SOURCE)


def documentary_parcel(card=None):
    facts = {f: [] for f in (*official.FIELDS, 'official_boundary', 'krt', 'warehouse_project_use', 'applicable_obstacle')}
    if card:
        for o in card['observations']:
            facts[o['field']].append(dict(value=o['value'], source=dict(card['source'], article=o['article'])))
    p = {field: next((o['value'] for o in facts[field]), None) for field in official.FIELDS}
    return dict(p, cadastral_number=NUMBER, address=None, cadastral_value_rub=None, observations=facts)


def test_perovo_documentary_report(monkeypatch):
    card = json.loads((Path(__file__).parents[1] / 'data/moscow-867.json').read_text())
    monkeypatch.setattr(official, 'parcel', lambda *_: documentary_parcel(card))
    report = official.build_report(None, NUMBER)
    assert report['parcel']['area_m2'] == 11167
    assert report['verdict'] == 'insufficient_data' and report['requires_review'] is True
    assert report['model_status'] == 'model_not_ready' and report['model_version'] is None
    assert report['risks'][0]['basis'][0]['url'].startswith('https://vestnikmoscow.mos.ru/')
    assert 'permitted_use' in report['missing_data']
    assert report['training_card']['assessment']['label_status'] == 'draft'
    assert report['training_card']['assessment']['verdict'] is None


def test_unknown_is_report_not_failure(monkeypatch):
    monkeypatch.setattr(official, 'parcel', lambda *_: documentary_parcel())
    report = official.build_report(None, NUMBER)
    assert report['verdict'] == 'insufficient_data'
    assert report['risks'] == [] and report['data_sources'] == []
    assert report['parcel']['geometry'] is None


def test_verified_applicable_obstacle_has_priority(monkeypatch):
    p = documentary_parcel()
    p['observations']['applicable_obstacle'] = [dict(value=dict(confirmed=True, applicable=True),
        source=dict(SOURCE, article='п. 1', verification_status='verified'))]
    monkeypatch.setattr(official, 'parcel', lambda *_: p)
    assert official.build_report(None, NUMBER)['verdict'] == 'obstacle_found'


def test_zip_keeps_member_and_fingerprint(tmp_path, monkeypatch):
    path = tmp_path / 'kpt.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('data/kpt.xml', '<KPT><Parcel CadastralNumber="77:03:0006007:16"/></KPT>')
    rows = []
    import hashlib
    monkeypatch.setattr('app.import_official.store_document', lambda _, p: hashlib.sha256(p.read_bytes()).hexdigest())
    monkeypatch.setattr('app.import_official.add_observation', lambda _, *args: rows.append(args))
    class Session:
        def flush(self):
            pass
    assert import_kpt(Session(), path, 'КПТ № 1', '2026-11-30') == 4
    assert rows[0][3]['member'] == 'data/kpt.xml'
    assert len(rows[0][3]['sha256']) == 64
