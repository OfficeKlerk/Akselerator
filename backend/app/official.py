"""Append-only documentary observations; no inferred cadastral attributes."""
from datetime import datetime, timezone
from .rules import DISCLAIMER

FIELDS = ('cadastral_number', 'area_m2', 'land_category', 'permitted_use', 'geometry')
FIELD_LABELS = dict(cadastral_number='кадастровый номер в документе', area_m2='площадь',
                   land_category='категория земель', permitted_use='зарегистрированный ВРИ',
                   geometry='границы в известной системе координат')
VERDICTS = {'no_obstacles_found': 'Препятствий не выявлено', 'conditional': 'Допустимо при условиях',
            'obstacle_found': 'Выявлено препятствие', 'insufficient_data': 'Недостаточно данных'}


def add_observation(session, number, field, value, source):
    from sqlalchemy import select
    from .db import Observation
    existing = session.scalars(select(Observation).where(
        Observation.cadastral_number == number, Observation.field == field)).all()
    if not any(o.value == value and o.source == source for o in existing):
        session.add(Observation(cadastral_number=number, field=field, value=value, source=source))


def parcel(session, number, check_id=None):
    from sqlalchemy import select
    from .db import Observation
    rows = session.scalars(select(Observation).where(Observation.cadastral_number == number)
                           .order_by(Observation.id)).all()
    if check_id is not None:
        from types import SimpleNamespace
        from .db import Check
        from .check_storage import context
        check = session.get(Check, check_id)
        if check:
            rows += [SimpleNamespace(**o) for o in context(check)['observations']]
    facts = {field: [{'value': o.value, 'source': o.source} for o in rows if o.field == field]
             for field in (*FIELDS, 'official_boundary', 'krt', 'warehouse_project_use', 'applicable_obstacle',
                           'city_rules', 'restrictions', 'krt_stage')}
    result = {field: None for field in FIELDS}
    for field in FIELDS:
        values = [o['value'] for o in facts[field] if o['value'] is not None]
        # Conflicts must not be silently resolved by newest import.
        if values and all(v == values[0] for v in values):
            result[field] = values[0]
    result.update(cadastral_number=number, address=None, cadastral_value_rub=None,
                  observations=facts, geometry_crs=None)
    from . import gar
    try:
        address = gar.access().for_number(number)
    except (gar.SQLAlchemyError, ValueError):
        address = None
    if address:
        result['address'] = address['address']
        facts['address'] = [dict(value=address['address'], source=address['source'])]
        facts['cadastral_number'].append(dict(value=number, source=address['source']))
    return result


def build_report(session, number, check_id=None):
    from . import evidence
    p = parcel(session, number) if check_id is None else parcel(session, number, check_id)
    facts = p['observations']
    policy = evidence.default_policy()
    saved_context = None
    if check_id is not None:
        from .db import Check
        from .check_storage import context
        check = session.get(Check, check_id)
        if check:
            saved_context = context(check)
            policy.update(saved_context['freshness_days'])
    required_missing, stale = evidence.gaps(facts, policy)
    projects = ' / '.join(dict.fromkeys(str(o['value']) for o in facts['krt'] if o['value'] is not None))
    questions = [
        'Какой ВРИ зарегистрирован за участком? Нужна актуальная выписка ЕГРН / КПТ Росреестра.',
        'Что разрешают действующие ПЗЗ Москвы? Нужны актуальные текст регламента, карта зоны и ГПЗУ.',
        f'На какой стадии проект КРТ «{projects}»? Нужны действующее решение, договор КРТ и документация по планировке.',
        'Какие ограничения пересекают участок? Нужны официальные контуры участка и зон с известными системами координат.',
    ]
    if not projects:
        questions[2] = 'Включён ли участок в КРТ и на какой стадии проект? Нужны официальное решение, договор и документация по планировке.'
    missing = required_missing
    conflicts = []
    for field, observations in facts.items():
        values = [o['value'] for o in observations if o['value'] is not None]
        if values and any(value != values[0] for value in values[1:]):
            conflicts.append(field)
    reasons = [f'Нет данных: {evidence.LABELS.get(f, FIELD_LABELS.get(f, f))}' for f in missing] + [f'Расхождение источников: {FIELD_LABELS.get(f, f)}' for f in conflicts]
    reasons += [f'Нужно подтвердить актуальность: {evidence.LABELS[f]}' for f in stale]
    if any(o['source'].get('verification_status') == 'user_provided_transcription'
           for observations in facts.values() for o in observations):
        reasons.append('Сверить переданные сведения с оригиналом официального постановления № 867-ПП: PDF ещё не загружен.')
    if any(o['source'].get('signature_status') == 'not_verified'
           for observations in facts.values() for o in observations):
        reasons.append('Электронная подпись клиентской выписки автоматически не проверена. Если дата подписания отсутствует в XML, она остаётся неизвестной; свежесть оценивается по дате формирования документа.')
    risks = []
    if projects:
        project_use = '; '.join(str(o['value']) for o in facts['warehouse_project_use'] if o['value'] is not None)
        risks.append(dict(id='krt', level='medium', title=f'КРТ «{projects}»: условия размещения отдельного склада',
            finding=f'Участок включён в проект КРТ «{projects}». '
                    + (project_use or 'Нет данных о допустимости отдельного склада в проекте')
                    + '. Это риск, а не установленный запрет строительства.',
            basis=[o['source'] for key in ('krt', 'warehouse_project_use') for o in facts[key]],
            recommendation='Сопоставить зарегистрированный ВРИ, действующие ПЗЗ и стадию реализации КРТ.', zone_ids=[]))
    now = datetime.now(timezone.utc).isoformat()
    sources = []
    for observations in facts.values():
        for o in observations:
            if o['source'] not in sources:
                sources.append(o['source'])
    # An obstacle is decisive only after applicability and the document clause
    # have been explicitly verified; project-use omission alone is not one.
    obstacles = [o for o in facts['applicable_obstacle'] if isinstance(o['value'], dict)
                 and o['value'].get('confirmed') is True and o['value'].get('applicable') is True
                 and o['source'].get('article') and o['source'].get('verification_status') == 'verified']
    verdict = 'obstacle_found' if obstacles else ('insufficient_data' if required_missing or stale or conflicts else 'conditional')
    for i, o in enumerate(obstacles):
        risks.append(dict(id=f'obstacle-{i}', level='high', title='Подтверждённое препятствие',
            finding=o['value'].get('finding', 'Применимым документом подтверждено препятствие для отдельного склада.'),
            basis=[o['source']], recommendation='Проверить возможность устранения препятствия по указанному документу.', zone_ids=[]))
    assessment = dict(verdict=None, proposed_verdict=verdict, requires_review=None,
                      proposed_requires_review=True, review_reasons=reasons,
                      basis=sources, label_status='draft', confirmed_at=None)
    return dict(overall_level='high' if obstacles else 'medium', summary=f'Предварительная проверка отдельного склада: {VERDICTS[verdict].lower()}.',
        documents=saved_context['documents'] if saved_context else [],
        parcel=p, zones=[], risks=risks, pluses=[], conditions=questions,
        verdict=verdict, verdict_label=VERDICTS[verdict], requires_review=True,
        next_action=evidence.action(number, required_missing, stale),
        stale_data=stale, freshness_days=policy,
        required_documents=[evidence.LABELS[f] for f in (*required_missing, *stale) if f not in evidence.EGRN_FIELDS],
        review_reasons=reasons, review_questions=questions, missing_data=missing, conflicts=conflicts,
        intersection_status='not_calculated', model_status='model_not_ready', model_version=None,
        basis=sources, data_sources=[dict(name=s['document'], fetched_at=now, **s) for s in sources],
        generated_at=now, disclaimer=DISCLAIMER,
        training_card=dict(schema_version='1.0.0', cadastral_number=number, purpose='warehouse',
            features=dict(observations=facts, missing_data=missing, conflicts=conflicts,
                          stale_data=stale, freshness_days=policy,
                          intersection_status='not_calculated'), assessment=assessment))
