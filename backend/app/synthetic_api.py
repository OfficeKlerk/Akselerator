"""Public, stateless synthetic-model demo. Also runs without the main app/DB."""
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Request

from . import synthetic_model as model

MAX_BYTES = 1_000_000
MAX_CARDS = 32
MODEL_PATH = Path(os.environ.get('SYNTHETIC_MODEL_PATH',
                  Path(__file__).resolve().parents[2] / 'models/synthetic-warehouse-v1.json'))
EXAMPLES_PATH = Path(__file__).resolve().parents[1] / 'data/synthetic-examples.jsonl'
router = APIRouter(prefix='/api/synthetic-model', tags=['Учебная модель'])

FIELD_LABELS = {
    'permitted_use': 'Вид использования', 'city_rules': 'Учебный режим ПЗЗ',
    'restrictions': 'Ограничения', 'krt_stage': 'Стадия КРТ',
    'height_ratio': 'Высота / учебный предел', 'coverage_ratio': 'Застройка / учебный предел',
    'missing_count': 'Недостающие сведения', 'conflict_count': 'Конфликты сведений',
    'stale_count': 'Устаревшие сведения', 'intersection_calculated': 'Расчёт пересечений',
    'source_reviewed': 'Учебная проверка источника', 'area_m2': 'Площадь, м²',
}
VALUE_LABELS = {
    'warehouse': 'Склад', 'other': 'Другое использование', 'unknown': 'Неизвестно',
    'allowed': 'Разрешено', 'conditional': 'При условиях', 'prohibited': 'Запрещено',
    'none': 'Нет', 'conditions': 'Есть условия', 'prohibition': 'Есть запрет',
    'absent': 'Отсутствует', 'planned': 'Планируется', 'active': 'Реализуется',
}
GUIDANCE = {
    'no_obstacles_found': 'В этом учебном сценарии модель не обнаружила препятствий. Проверьте полноту искусственных исходных сведений.',
    'conditional': 'Модель отнесла сценарий к условно допустимым. Посмотрите, какие параметры повлияли на результат, в объяснении ниже.',
    'obstacle_found': 'Модель обнаружила препятствие в учебном сценарии. Просмотрите режим ПЗЗ и ограничения, указанные в карточке.',
    'insufficient_data': 'Для учебной оценки не хватает надёжных сведений. Проверьте пропуски, конфликты, актуальность и неизвестные значения.',
}


@lru_cache(maxsize=1)
def load_model():
    try:
        value = json.loads(MODEL_PATH.read_text(encoding='utf-8'))
        if (value.get('format_version') != model.VERSION
                or value.get('model_status') != 'synthetic_demo'
                or value.get('feature_names') != list(model.FEATURES)
                or value.get('classes') != list(model.CLASSES)):
            raise ValueError('incompatible model')
        return value
    except (OSError, ValueError, AttributeError) as exc:
        raise HTTPException(503, 'Учебная модель недоступна. Проверьте файл модели на сервере.') from exc


def build_report(card):
    prediction = model.predict(load_model(), card)
    values = model.vector(card)
    numeric = dict(zip(model.NUMERIC, values[-len(model.NUMERIC):]))
    facts = []
    for field in model.CATEGORIES:
        value = card['features']['observations'][field][0]['value']
        facts.append(dict(label=FIELD_LABELS[field], value=VALUE_LABELS[value]))
    for field, value in numeric.items():
        if field in ('source_reviewed', 'intersection_calculated'):
            display = 'Да' if value else 'Нет'
        else:
            display = f'{value:g}'
        facts.append(dict(label=FIELD_LABELS[field], value=display))
    explanation = []
    for step in prediction['decision_path']:
        field, _, category = step['feature'].partition('=')
        if category:
            matches = step['value'] == 1
            description = f'{FIELD_LABELS[field]}: {"соответствует" if matches else "не соответствует"} «{VALUE_LABELS[category]}».'
        else:
            comparison = 'не больше' if step['comparison'] == '<=' else 'больше'
            description = f'{FIELD_LABELS[field]}: {step["value"]:g} — {comparison} порога {step["threshold"]:g}.'
        explanation.append(description)
    expected = card.get('synthetic_target')
    if expected not in model.CLASSES:
        expected = None
    return dict(**prediction, cadastral_number=card['cadastral_number'],
                generated_at=datetime.now(timezone.utc).isoformat(),
                guidance=GUIDANCE[prediction['demo_verdict']], facts=facts,
                explanation=explanation, expected_verdict=expected,
                expected_label=model.LABELS[model.CLASSES.index(expected)] if expected else None,
                matches_target=prediction['demo_verdict'] == expected if expected else None)


@router.get('/examples')
def examples():
    fitted = load_model()
    try:
        cards = model.read_cards(EXAMPLES_PATH)
    except (OSError, ValueError) as exc:
        raise HTTPException(503, 'Учебные примеры недоступны на сервере.') from exc
    return dict(model_version=model.VERSION, model_status='synthetic_demo', notice=model.NOTICE,
                training_cards=fitted['training']['training_cards'],
                examples=[dict(title=f'Пример {i + 1}: {model.LABELS[model.CLASSES.index(c["synthetic_target"])]}', card=c)
                          for i, c in enumerate(cards)])


@router.post('/reports')
async def reports(request: Request):
    if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
        raise HTTPException(415, 'Отправьте искусственные карточки в формате JSON.')
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BYTES:
            raise HTTPException(413, 'Максимальный размер запроса — 1 МБ.')
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        raise HTTPException(422, 'Не удалось прочитать JSON карточек.') from None
    cards = payload.get('cards') if isinstance(payload, dict) else None
    if not isinstance(cards, list) or not 1 <= len(cards) <= MAX_CARDS:
        raise HTTPException(422, f'Передайте от 1 до {MAX_CARDS} карточек в поле cards.')
    # Validate the whole batch before inference; never write user data to disk/DB.
    for index, card in enumerate(cards, 1):
        try:
            model.vector(card)
            if not isinstance(card.get('card_id'), str) or not 1 <= len(card['card_id']) <= 200:
                raise ValueError('Нужен идентификатор card_id длиной от 1 до 200 символов')
        except ValueError as exc:
            raise HTTPException(422, f'Карточка {index}: {exc}') from None
    return dict(reports=[build_report(c) for c in cards])


app = FastAPI(title='ПРАВОЗОР — учебная модель')
app.include_router(router)
