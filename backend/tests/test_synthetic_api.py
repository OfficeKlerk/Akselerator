"""HTTP integration tests against the saved model, without a database or mocks."""
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import synthetic_api as api
from app import synthetic_model as model


class SyntheticApiTests(unittest.TestCase):
    def setUp(self):
        api.load_model.cache_clear()
        self.client = TestClient(api.app)
        self.cards = model.read_cards(api.EXAMPLES_PATH)

    def tearDown(self):
        self.client.close()
        api.load_model.cache_clear()

    def test_examples_and_batch_inference_match_saved_model(self):
        response = self.client.get('/api/synthetic-model/examples')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['examples']), 4)
        response = self.client.post('/api/synthetic-model/reports', json={'cards': self.cards})
        self.assertEqual(response.status_code, 200)
        reports = response.json()['reports']
        self.assertEqual(len(reports), 4)
        for card, report in zip(self.cards, reports):
            expected = model.predict(api.load_model(), card)
            self.assertEqual(report['demo_verdict'], expected['demo_verdict'])
            self.assertEqual(report['class_shares'], expected['class_shares'])
            self.assertEqual(report['model_status'], 'synthetic_demo')
            self.assertTrue(report['requires_review'])
            self.assertTrue(report['matches_target'])
            self.assertEqual(len(report['explanation']), len(expected['decision_path']))
            self.assertEqual(len(report['facts']), 12)

    def test_user_upload_without_target_and_wrong_target_do_not_change_inference(self):
        card = deepcopy(self.cards[0])
        original = api.build_report(card)
        card.pop('synthetic_target')
        response = self.client.post('/api/synthetic-model/reports', json={'cards': [card]})
        report = response.json()['reports'][0]
        self.assertEqual(report['demo_verdict'], original['demo_verdict'])
        self.assertIsNone(report['matches_target'])
        card['synthetic_target'] = 'obstacle_found'
        response = self.client.post('/api/synthetic-model/reports', json={'cards': [card]})
        report = response.json()['reports'][0]
        self.assertEqual(report['demo_verdict'], original['demo_verdict'])
        self.assertFalse(report['matches_target'])

    def test_rejects_real_or_malformed_cards_and_entire_bad_batch(self):
        real = dict(self.cards[0], synthetic=False, cadastral_number='77:03:0006007:16')
        for invalid in (real, {}, [], None, 'card', dict(self.cards[0], card_id='')):
            with self.subTest(invalid=invalid):
                response = self.client.post('/api/synthetic-model/reports', json={'cards': [self.cards[0], invalid]})
                self.assertEqual(response.status_code, 422)
                self.assertIn('Карточка 2:', response.json()['detail'])
                self.assertNotIn('reports', response.json())

    def test_batch_and_body_limits(self):
        for payload in ({'cards': []}, {'cards': self.cards * 9}, [], {}, {'cards': 'bad'}):
            response = self.client.post('/api/synthetic-model/reports', json=payload)
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.post('/api/synthetic-model/reports', json={'cards': self.cards * 8}).status_code, 200)
        response = self.client.post('/api/synthetic-model/reports', content=b'x' * (api.MAX_BYTES + 1), headers={'Content-Type': 'application/json'})
        self.assertEqual(response.status_code, 413)
        response = self.client.post('/api/synthetic-model/reports', content=b'{invalid', headers={'Content-Type': 'application/json'})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.post('/api/synthetic-model/reports', content=b'{}').status_code, 415)

    def test_missing_model_has_actionable_error(self):
        with patch.object(api, 'MODEL_PATH', Path('/nonexistent/pravozor-synthetic-model.json')):
            response = self.client.get('/api/synthetic-model/examples')
            self.assertEqual(response.status_code, 503)
            self.assertIn('модель недоступна', response.json()['detail'])


if __name__ == '__main__':
    unittest.main()
