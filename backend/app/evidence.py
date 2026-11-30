"""Purpose-specific evidence gaps and persisted freshness policy (days)."""
from datetime import date
import json
from pathlib import Path

EGRN_FIELDS = ('cadastral_number', 'area_m2', 'land_category', 'permitted_use', 'official_boundary')
LABELS = dict(cadastral_number='кадастровый номер', area_m2='площадь', land_category='категория земель',
              permitted_use='зарегистрированный ВРИ', official_boundary='границы участка',
              city_rules='действующие ПЗЗ Москвы: регламент и карта территориальной зоны',
              restrictions='официальные сведения об ограничениях и их контурах',
              krt_stage='действующее решение и документы о стадии реализации КРТ')
DOCUMENT_NAME = 'Выписка из ЕГРН об объекте недвижимости'


def default_policy():
    return json.loads((Path(__file__).parent.parent / 'data/freshness-policy.json').read_text())


def gaps(facts, policy, today=None):
    today = today or date.today()
    required = list(EGRN_FIELDS) + ['city_rules', 'restrictions']
    if facts.get('krt'):
        required.append('krt_stage')
    missing, stale = [], []
    for field in required:
        values = [o for o in facts.get(field, []) if o['value'] is not None
                  and o['source'].get('verification_status') != 'user_provided_transcription']
        if not values:
            missing.append(field)
            continue
        fresh = []
        for o in values:
            try:
                document_date = date.fromisoformat(o['source']['date'][:10])
                if o['source'].get('signed_at'):
                    document_date = min(document_date, date.fromisoformat(o['source']['signed_at'][:10]))
                age = (today - document_date).days
                if 0 <= age <= policy[field]:
                    fresh.append(o)
            except (KeyError, ValueError, TypeError):
                continue
        if not fresh:
            stale.append(field)
    return missing, stale


def action(number, missing, stale):
    fields = [f for f in (*missing, *stale) if f in EGRN_FIELDS]
    if not fields:
        return None
    return dict(type='upload_egrn_extract', cadastral_number=number, document_name=DOCUMENT_NAME,
                fields=list(dict.fromkeys(fields)), reasons=[LABELS[f] for f in dict.fromkeys(fields)],
                order_url='https://www.gosuslugi.ru/600359/1/form')
