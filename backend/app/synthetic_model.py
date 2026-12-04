"""Offline synthetic warehouse experiment: generate, train and predict (stdlib only).

Targets describe an invented teaching policy, not Russian law. Nothing from this
module is imported by the application or used to confirm real training labels.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import random

VERSION = 'synthetic-warehouse/1.0.0'
CLASSES = ('no_obstacles_found', 'conditional', 'obstacle_found', 'insufficient_data')
LABELS = ('Препятствий не выявлено', 'Допустимо при условиях',
          'Выявлено препятствие', 'Недостаточно данных')
CATEGORIES = {
    'permitted_use': ('warehouse', 'other', 'unknown'),
    'city_rules': ('allowed', 'conditional', 'prohibited', 'unknown'),
    'restrictions': ('none', 'conditions', 'prohibition', 'unknown'),
    'krt_stage': ('absent', 'planned', 'active', 'unknown'),
}
NUMERIC = ('height_ratio', 'coverage_ratio', 'missing_count', 'conflict_count',
           'stale_count', 'intersection_calculated', 'source_reviewed', 'area_m2')
FEATURES = tuple(f'{field}={value}' for field, values in CATEGORIES.items()
                 for value in values) + NUMERIC
NOTICE = ('Учебная модель на искусственных карточках. Метки заданы генератором; '
          'качество на реальных участках не измерялось. Результат требует проверки человеком.')


def teaching_target(s):
    """The generator's explicit, fictional policy. Never called by predict()."""
    if s['source_reviewed'] and (s['city_rules'] == 'prohibited'
                                or s['restrictions'] == 'prohibition'):
        return 'obstacle_found'
    if (any(s[key] == 'unknown' for key in CATEGORIES)
            or s['missing_count'] or s['conflict_count'] or s['stale_count']
            or not s['intersection_calculated'] or not s['source_reviewed']):
        return 'insufficient_data'
    if (s['permitted_use'] != 'warehouse' or s['city_rules'] == 'conditional'
            or s['restrictions'] == 'conditions' or s['krt_stage'] != 'absent'
            or s['height_ratio'] > 1 or s['coverage_ratio'] > 1):
        return 'conditional'
    return 'no_obstacles_found'


def _scenario(rng):
    weights = ((80, 15, 5), (60, 25, 10, 5), (65, 20, 10, 5), (70, 10, 15, 5))
    s = {key: rng.choices(values, weights=w)[0]
         for (key, values), w in zip(CATEGORIES.items(), weights)}
    s.update(height_ratio=round(rng.uniform(.25, 1.15), 3),
             coverage_ratio=round(rng.uniform(.2, 1.15), 3),
             missing_count=rng.choices((0, 1, 2, 3), (85, 7, 5, 3))[0],
             conflict_count=int(rng.random() < .1), stale_count=int(rng.random() < .1),
             intersection_calculated=int(rng.random() < .95),
             source_reviewed=int(rng.random() < .95), area_m2=rng.randint(500, 50000))
    return s


def _card(s, index, group, target):
    source = dict(document='СИНТЕТИЧЕСКИЙ документ — не ЕГРН и не ПЗЗ',
                  date=None, article='Учебный сценарий', synthetic=True,
                  verification_status='synthetic_only')
    observed = {key: [{'value': value, 'source': dict(source)}]
                for key, value in s.items() if key not in
                ('missing_count', 'conflict_count', 'stale_count', 'intersection_calculated')}
    return dict(schema_version='1.0.0', synthetic=True, generator_version=VERSION,
                synthetic_group=group, card_id=f'synthetic-{index:06d}',
                cadastral_number=f'77:SYNTHETIC:{index:06d}', purpose='warehouse',
                features=dict(observations=observed,
                    missing_data=[f'synthetic_missing_{i}' for i in range(s['missing_count'])],
                    conflicts=[f'synthetic_conflict_{i}' for i in range(s['conflict_count'])],
                    stale_data=[f'synthetic_stale_{i}' for i in range(s['stale_count'])],
                    intersection_status='calculated' if s['intersection_calculated'] else 'not_calculated'),
                assessment=dict(verdict=None, requires_review=None, basis=[],
                                label_status='draft', confirmed_at=None),
                synthetic_target=target)


def generate(count=4000, seed=42):
    """Balanced classes; two revisions per scenario, always split together."""
    if count < 80 or count % 8:
        raise ValueError('Число карточек должно быть кратно 8 и не меньше 80')
    rng, cards, used, counts = random.Random(seed), [], set(), Counter()
    while len(cards) < count:
        s = _scenario(rng)
        target = teaching_target(s)
        if counts[target] >= count // 4:
            continue
        # Ignore nuisance area when grouping identical decision profiles.
        profile = {k: v for k, v in s.items() if k != 'area_m2'}
        group = hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
        if group in used:
            continue
        used.add(group)
        for _ in range(2):
            s['area_m2'] = rng.randint(500, 50000)
            cards.append(_card(s, len(cards), group, target))
            counts[target] += 1
    rng.shuffle(cards)
    return cards


def vector(card):
    """Allowlisted features only: no IDs, sources, target or assessment text."""
    if (not isinstance(card, dict) or card.get('synthetic') is not True or card.get('generator_version') != VERSION
            or card.get('schema_version') != '1.0.0' or card.get('purpose') != 'warehouse'
            or not str(card.get('cadastral_number', '')).startswith('77:SYNTHETIC:')):
        raise ValueError('Нужна искусственная карточка текущей версии для warehouse')
    try:
        f = card['features']
        observations = f['observations']
        values = {}
        for key in (*CATEGORIES, 'height_ratio', 'coverage_ratio', 'source_reviewed', 'area_m2'):
            rows = observations[key]
            if len(rows) != 1 or rows[0]['source'].get('synthetic') is not True:
                raise ValueError(f'Некорректное искусственное наблюдение: {key}')
            values[key] = rows[0]['value']
        for key, choices in CATEGORIES.items():
            if values[key] not in choices:
                raise ValueError(f'Неизвестная категория: {key}')
        for key in ('height_ratio', 'coverage_ratio', 'area_m2'):
            value = values[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f'Ожидается конечное положительное число: {key}')
        if type(values['source_reviewed']) is not int or values['source_reviewed'] not in (0, 1):
            raise ValueError('source_reviewed должен быть 0 или 1')
        for key, field in (('missing_count', 'missing_data'), ('conflict_count', 'conflicts'),
                           ('stale_count', 'stale_data')):
            if not isinstance(f[field], list) or not all(isinstance(v, str) for v in f[field]):
                raise ValueError(f'Ожидается список строк: {field}')
            values[key] = len(f[field])
        if f['intersection_status'] not in ('calculated', 'not_calculated'):
            raise ValueError('Неизвестный статус пересечений')
        values['intersection_calculated'] = int(f['intersection_status'] == 'calculated')
        return [float(values[key] == choice) for key, choices in CATEGORIES.items() for choice in choices] + [float(values[k]) for k in NUMERIC]
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise ValueError('Неполная или некорректная искусственная карточка') from exc


def split_cards(cards, seed=42):
    """Stratified 80/20 split by decision profile; same parcel never crosses it."""
    groups, by_label = defaultdict(list), defaultdict(list)
    ids = set()
    for card in cards:
        vector(card)
        if card.get('synthetic_target') not in CLASSES:
            raise ValueError('Отсутствует искусственная целевая метка')
        if card.get('card_id') in ids or not isinstance(card.get('card_id'), str):
            raise ValueError('Идентификаторы карточек должны быть уникальны')
        ids.add(card['card_id'])
        assessment = card.get('assessment', {})
        if (assessment.get('label_status') != 'draft' or assessment.get('verdict') is not None
                or assessment.get('requires_review') is not None or assessment.get('confirmed_at') is not None):
            raise ValueError('Искусственные карточки должны оставаться неподтверждёнными черновиками')
        # Derive groups from actual model inputs, not caller-provided IDs.
        groups[tuple(vector(card)[:-1])].append(card)
    for group in groups.values():
        labels = {c['synthetic_target'] for c in group}
        if len(labels) != 1:
            raise ValueError('Одинаковые признаки имеют противоречивые метки')
        by_label[labels.pop()].append(group)
    train, test, rng = [], [], random.Random(seed)
    for label in CLASSES:
        candidates = sorted(by_label[label], key=lambda g: tuple(vector(g[0])[:-1]))
        if len(candidates) < 5:
            raise ValueError(f'Нужно минимум 5 разных сценариев класса {label}')
        rng.shuffle(candidates)
        n_test = max(1, round(len(candidates) * .2))
        test.extend(c for group in candidates[:n_test] for c in group)
        train.extend(c for group in candidates[n_test:] for c in group)
    return train, test


def fit_tree(x, y, max_depth=10, min_leaf=4):
    """CART classifier: choose thresholds minimizing weighted Gini impurity."""
    def build(indices, depth):
        counts = [sum(y[i] == c for i in indices) for c in range(len(CLASSES))]
        node = {'counts': counts}
        size = len(indices)
        parent_impurity = size - sum(n * n for n in counts) / size
        if depth >= max_depth or size < 2 * min_leaf or max(counts) == size:
            return node
        best, split = parent_impurity, None
        for feature in range(len(FEATURES)):
            ordered = sorted(indices, key=lambda i: x[i][feature])
            left, right = [0] * len(CLASSES), counts.copy()
            for position in range(size - 1):
                i, j = ordered[position], ordered[position + 1]
                left[y[i]] += 1
                right[y[i]] -= 1
                n_left, n_right = position + 1, size - position - 1
                if min(n_left, n_right) < min_leaf or x[i][feature] == x[j][feature]:
                    continue
                impurity = size - sum(n * n for n in left) / n_left - sum(n * n for n in right) / n_right
                if impurity < best - 1e-12:
                    best = impurity
                    split = feature, (x[i][feature] + x[j][feature]) / 2
        if split is not None:
            feature, threshold = split
            node.update(feature=feature, threshold=threshold,
                        left=build([i for i in indices if x[i][feature] <= threshold], depth + 1),
                        right=build([i for i in indices if x[i][feature] > threshold], depth + 1))
        return node
    return build(list(range(len(y))), 0)


def _leaf(tree, row):
    path = []
    while 'feature' in tree:
        i, threshold = tree['feature'], tree['threshold']
        left = row[i] <= threshold
        path.append(dict(feature=FEATURES[i], value=row[i],
                         comparison='<=' if left else '>', threshold=threshold))
        tree = tree['left' if left else 'right']
    return tree['counts'], path


def _class_index(tree, row):
    counts, _ = _leaf(tree, row)
    return max(range(len(CLASSES)), key=lambda i: counts[i])


def evaluate(tree, cards):
    matrix = [[0] * len(CLASSES) for _ in CLASSES]
    for card in cards:
        matrix[CLASSES.index(card['synthetic_target'])][_class_index(tree, vector(card))] += 1
    per_class = {}
    for i, label in enumerate(CLASSES):
        tp, actual, predicted = matrix[i][i], sum(matrix[i]), sum(row[i] for row in matrix)
        precision, recall = tp / predicted if predicted else 0, tp / actual if actual else 0
        per_class[label] = dict(precision=precision, recall=recall,
                               f1=2 * precision * recall / (precision + recall) if precision + recall else 0,
                               support=actual)
    return dict(accuracy=sum(matrix[i][i] for i in range(len(CLASSES))) / len(cards),
                macro_f1=sum(m['f1'] for m in per_class.values()) / len(CLASSES),
                class_order=list(CLASSES), confusion_matrix=matrix,
                confusion_matrix_axes='rows: actual, columns: predicted', per_class=per_class)


def train(cards, seed=42, max_depth=10, min_leaf=4):
    if not 1 <= max_depth <= 20 or min_leaf < 1:
        raise ValueError('Глубина должна быть от 1 до 20, размер листа — от 1')
    training, testing = split_cards(cards, seed)
    x = [vector(c) for c in training]
    y = [CLASSES.index(c['synthetic_target']) for c in training]
    tree = fit_tree(x, y, max_depth, min_leaf)
    fingerprint = hashlib.sha256(json.dumps(cards, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    metadata = dict(seed=seed, max_depth=max_depth, min_leaf=min_leaf,
                    dataset_sha256=fingerprint, training_cards=len(training), test_cards=len(testing),
                    training_groups=len({tuple(vector(c)[:-1]) for c in training}),
                    test_groups=len({tuple(vector(c)[:-1]) for c in testing}),
                    split='80/20 stratified by class, grouped by features excluding nuisance area',
                    training_class_counts=dict(Counter(c['synthetic_target'] for c in training)),
                    test_class_counts=dict(Counter(c['synthetic_target'] for c in testing)))
    model = dict(format_version=VERSION, model_status='synthetic_demo',
                 algorithm='CART / Gini', feature_names=list(FEATURES), classes=list(CLASSES),
                 training=metadata, tree=tree, notice=NOTICE)
    metrics = dict(model_status='synthetic_demo', training=metadata,
                   train=evaluate(tree, training), test=evaluate(tree, testing),
                   majority_baseline_accuracy=max(Counter(c['synthetic_target'] for c in testing).values()) / len(testing),
                   notice=NOTICE,
                   limitation='Отложенные сценарии того же генератора; независимой реальной разметки нет.')
    return model, metrics


def predict(model, card):
    if (not isinstance(model, dict) or model.get('format_version') != VERSION or model.get('model_status') != 'synthetic_demo'
            or model.get('feature_names') != list(FEATURES) or model.get('classes') != list(CLASSES)):
        raise ValueError('Несовместимый формат учебной модели')
    counts, path = _leaf(model['tree'], vector(card))
    index = max(range(len(CLASSES)), key=lambda i: counts[i])
    return dict(card_id=card.get('card_id'), model_status='synthetic_demo',
                model_version=VERSION, demo_verdict=CLASSES[index], demo_verdict_label=LABELS[index],
                requires_review=True,
                class_shares={label: counts[i] / sum(counts) for i, label in enumerate(CLASSES)},
                scores_meaning='Доли учебных примеров в листе дерева, не вероятность юридического исхода',
                decision_path=path, notice=NOTICE)


def read_cards(path):
    cards = []
    with Path(path).open(encoding='utf-8') as stream:
        for line in stream:
            if line.strip():
                cards.append(json.loads(line))
    if not cards:
        raise ValueError('Файл карточек пуст')
    return cards


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    gen = commands.add_parser('generate', help='Создать искусственные карточки JSONL')
    gen.add_argument('--output', type=Path, required=True)
    gen.add_argument('--count', type=int, default=4000)
    gen.add_argument('--seed', type=int, default=42)
    fit = commands.add_parser('train', help='Обучить дерево и сохранить оценку на отложенных сценариях')
    fit.add_argument('--cards', type=Path, required=True)
    fit.add_argument('--model', type=Path, required=True)
    fit.add_argument('--metrics', type=Path, required=True)
    fit.add_argument('--seed', type=int, default=42)
    fit.add_argument('--max-depth', type=int, default=10)
    fit.add_argument('--min-leaf', type=int, default=4)
    infer = commands.add_parser('predict', help='Применить сохранённую модель к искусственным карточкам')
    infer.add_argument('--cards', type=Path, required=True)
    infer.add_argument('--model', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == 'generate':
            cards = generate(args.count, args.seed)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(''.join(json.dumps(c, ensure_ascii=False) + '\n' for c in cards), encoding='utf-8')
            print(json.dumps(dict(cards=len(cards), output=str(args.output)), ensure_ascii=False))
        elif args.command == 'train':
            paths = [args.cards.resolve(), args.model.resolve(), args.metrics.resolve()]
            if len(set(paths)) != 3:
                raise ValueError('Пути карточек, модели и метрик должны различаться')
            model, metrics = train(read_cards(args.cards), args.seed, args.max_depth, args.min_leaf)
            write_json(args.model, model)
            write_json(args.metrics, metrics)
            print(json.dumps(dict(test_accuracy=metrics['test']['accuracy'],
                                  test_macro_f1=metrics['test']['macro_f1'], model=str(args.model)), ensure_ascii=False))
        else:
            model = json.loads(args.model.read_text(encoding='utf-8'))
            predictions = [predict(model, c) for c in read_cards(args.cards)]
            for prediction in predictions:
                print(json.dumps(prediction, ensure_ascii=False))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.exit(2, f'Ошибка: {exc}\n')


if __name__ == '__main__':
    main()
