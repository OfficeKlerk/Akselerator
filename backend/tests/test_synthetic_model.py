"""Standalone tests: PYTHONPATH=backend python3 -m unittest discover -s backend/tests -p test_synthetic_model.py."""
from collections import Counter
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app import synthetic_model as sm


class SyntheticModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cards = sm.generate(800, seed=7)
        cls.model, cls.metrics = sm.train(cls.cards, seed=13)

    def test_reproducibility_and_artificial_provenance(self):
        self.assertEqual(self.cards, sm.generate(800, seed=7))
        self.assertNotEqual(self.cards, sm.generate(800, seed=8))
        self.assertEqual(Counter(c['synthetic_target'] for c in self.cards), dict.fromkeys(sm.CLASSES, 200))
        for card in self.cards:
            self.assertTrue(card['synthetic'])
            self.assertEqual(card['assessment']['label_status'], 'draft')
            self.assertIsNone(card['assessment']['verdict'])
            self.assertIsNone(card['assessment']['confirmed_at'])
            self.assertTrue(card['cadastral_number'].startswith('77:SYNTHETIC:'))
            for rows in card['features']['observations'].values():
                self.assertEqual(rows[0]['source']['verification_status'], 'synthetic_only')

    def test_parcel_revisions_and_identical_profiles_do_not_leak(self):
        train, test = sm.split_cards(self.cards)
        self.assertEqual(len(train) + len(test), len(self.cards))
        for key in ('card_id', 'synthetic_group', 'cadastral_number'):
            self.assertFalse({c[key] for c in train} & {c[key] for c in test})
        self.assertFalse({tuple(sm.vector(c)[:-1]) for c in train} &
                         {tuple(sm.vector(c)[:-1]) for c in test})
        self.assertEqual(set(c['synthetic_target'] for c in test), set(sm.CLASSES))
        renamed = deepcopy(self.cards)
        for i, card in enumerate(renamed):
            card['synthetic_group'] = str(i)
        other_train, other_test = sm.split_cards(renamed)
        self.assertEqual([c['card_id'] for c in train], [c['card_id'] for c in other_train])
        self.assertEqual([c['card_id'] for c in test], [c['card_id'] for c in other_test])

    def test_target_identifiers_and_assessment_are_not_features(self):
        card = deepcopy(self.cards[0])
        original = sm.predict(self.model, card)
        expected = sm.vector(card)
        card['synthetic_target'] = 'totally_wrong'
        card['assessment'] = {'verdict': 'obstacle_found', 'review_reasons': ['SECRET TARGET']}
        card['cadastral_number'] = '77:SYNTHETIC:replacement'
        card['synthetic_group'] = 'SECRET TARGET'
        self.assertEqual(sm.vector(card), expected)
        self.assertEqual(sm.predict(self.model, card), original)
        del card['synthetic_target']
        del card['assessment']
        self.assertEqual(sm.predict(self.model, card), original)

    def test_prediction_uses_learned_tree_not_teacher(self):
        with patch.object(sm, 'teaching_target', side_effect=AssertionError('teacher called')):
            prediction = sm.predict(self.model, self.cards[0])
        self.assertTrue(prediction['requires_review'])
        self.assertEqual(prediction['model_status'], 'synthetic_demo')
        altered = deepcopy(self.model)
        altered['tree'] = {'counts': [0, 0, 1, 0]}
        self.assertEqual(sm.predict(altered, self.cards[0])['demo_verdict'], 'obstacle_found')
        self.assertAlmostEqual(sum(prediction['class_shares'].values()), 1)

    def test_tree_learns_threshold_from_targets(self):
        x = [[float(i)] + [0.] * (len(sm.FEATURES) - 1) for i in range(10)]
        y = [0] * 4 + [2] * 6
        tree = sm.fit_tree(x, y, min_leaf=1)
        self.assertEqual(tree['threshold'], 3.5)
        self.assertEqual([sm._class_index(tree, row) for row in x], y)
        opposite = [2] * 4 + [0] * 6
        other = sm.fit_tree(x, opposite, min_leaf=1)
        self.assertEqual([sm._class_index(other, row) for row in x], opposite)

    def test_metrics_and_saved_model_roundtrip(self):
        restored = json.loads(json.dumps(self.model))
        self.assertEqual(sm.predict(restored, self.cards[0]), sm.predict(self.model, self.cards[0]))
        test = self.metrics['test']
        self.assertEqual(sum(sum(row) for row in test['confusion_matrix']), 160)
        self.assertGreater(test['macro_f1'], .75)
        self.assertGreater(test['accuracy'], self.metrics['majority_baseline_accuracy'] + .4)
        self.assertEqual(self.model, sm.train(self.cards, seed=13)[0])

    def test_reject_real_malformed_and_confirmed_training_data(self):
        for mutate in (
            lambda c: c.update(synthetic=False),
            lambda c: c.update(cadastral_number='77:03:0006007:16'),
            lambda c: c.update(purpose='izhs'),
            lambda c: c['features']['observations']['height_ratio'][0].update(value=float('nan')),
            lambda c: c['features']['observations']['permitted_use'][0].update(value='unrecognized'),
            lambda c: c['features'].pop('conflicts'),
        ):
            card = deepcopy(self.cards[0])
            mutate(card)
            with self.assertRaises(ValueError):
                sm.predict(self.model, card)
        confirmed = deepcopy(self.cards)
        confirmed[0]['assessment']['label_status'] = 'confirmed'
        with self.assertRaises(ValueError):
            sm.train(confirmed)
        with self.assertRaises(ValueError):
            sm.predict(dict(self.model, format_version='other'), self.cards[0])

    def test_reject_conflicting_labels_and_small_dataset(self):
        cards = deepcopy(self.cards)
        groups = {}
        for card in cards:
            if card['synthetic_group'] in groups:
                card['synthetic_target'] = next(c for c in sm.CLASSES if c != card['synthetic_target'])
                break
            groups[card['synthetic_group']] = card
        with self.assertRaises(ValueError):
            sm.train(cards)
        with self.assertRaises(ValueError):
            sm.train(self.cards[:4])
        with self.assertRaises(ValueError):
            sm.generate(7)

    def test_cli_end_to_end_without_database_or_dependencies(self):
        env = dict(os.environ)
        env.pop('DATABASE_URL', None)
        env.pop('SECRET_KEY', None)
        env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1])
        def run(*args):
            return subprocess.run([sys.executable, '-m', 'app.synthetic_model', *args],
                                  env=env, text=True, capture_output=True, timeout=30)
        with tempfile.TemporaryDirectory() as tmp:
            cards, model, metrics = (str(Path(tmp) / name) for name in ('cards.jsonl', 'model.json', 'metrics.json'))
            for args in (
                ('generate', '--output', cards, '--count', '160'),
                ('train', '--cards', cards, '--model', model, '--metrics', metrics),
                ('predict', '--cards', cards, '--model', model),
            ):
                result = run(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(result.stdout.splitlines()), 160)
            original = Path(cards).read_bytes()
            failure = run('train', '--cards', cards, '--model', cards, '--metrics', metrics)
            self.assertEqual(failure.returncode, 2)
            self.assertEqual(Path(cards).read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
