import base64
import json
from hashlib import sha256
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient


class ReviewPageTests(unittest.TestCase):
    def setUp(self):
        from course_review import web
        self.web = web
        self.client = TestClient(self.web.app)
        self.addCleanup(self.client.close)

    def test_demo_review_is_offline_even_when_model_is_configured(self):
        page = self.client.get('/')
        self.assertIn('课程设计报告', page.text)
        self.assertEqual(self.client.get('/static/app.js').status_code, 200)
        self.assertEqual(self.client.get('/static/style.css').status_code, 200)
        with patch.dict(os.environ, COURSE_MODEL='local-model', COURSE_DEEPSEEK_KEY_FILE=''):
            config = self.client.get('/api/config').json()
            self.assertIs(config['configured'], True)
            self.assertFalse(config['prefer_online'])
            demo = self.client.get('/api/demo').content
            result = self.client.post('/api/review', files={'file': ('演示.DOCX', demo)},
                                      data={'instruction': config['instruction']}).json()
        audit = result['audit']
        self.assertTrue(audit['ok'], audit['errors'])
        self.assertTrue(audit['rows'])
        self.assertTrue(all(audit['gates'].values()))
        output = base64.b64decode(result['docx'])
        self.assertTrue(output.startswith(b'PK'))
        self.assertEqual(sha256(output).hexdigest(), audit['output_sha256'])

    def test_deepseek_config_and_offline_api_default(self):
        with patch.dict(os.environ, COURSE_MODEL='deepseek-flash', COURSE_DEEPSEEK_KEY_FILE='private/path',
                        COURSE_PREFER_ONLINE='1', COURSE_API_KEY='private-key'):
            settings = self.client.get('/api/config').json()
            self.assertEqual(settings, dict(configured=True, instruction=self.web.DEFAULT_INSTRUCTION,
                                            model='deepseek-flash', provider='DeepSeek', prefer_online=True))
            with patch.object(self.web, 'review', return_value=({'ok': False}, None)) as run:
                self.client.post('/api/review', files={'file': ('a.docx', b'doc')}, data={'instruction': '正文宋体'})
            run.assert_called_once_with(b'doc', '正文宋体', use_model=False)
            with patch.dict(os.environ, COURSE_PREFER_ONLINE='0'):
                self.assertFalse(self.client.get('/api/config').json()['prefer_online'])

    def test_failed_gate_blocks_output_and_retains_audit(self):
        audit = {'ok': False, 'gates': {'fingerprint': False}, 'errors': ['内容变化']}
        with patch.object(self.web, 'review', return_value=(audit, b'unsafe')) as run:
            result = self.client.post('/api/review', files={'file': ('a.docx', b'doc')},
                                      data={'instruction': '正文宋体'}).json()
        run.assert_called_once_with(b'doc', '正文宋体', use_model=False)
        self.assertEqual(result, {'audit': audit, 'docx': None})

    def test_explicit_opt_in(self):
        with patch.dict(os.environ, COURSE_MODEL='test'), patch.object(
            self.web, 'review', return_value=({'ok': False}, None)
        ) as run:
            self.client.post('/api/review', files={'file': ('a.docx', b'doc')},
                             data={'instruction': '正文宋体', 'use_model': True})
        run.assert_called_once_with(b'doc', '正文宋体', use_model=True)

    def test_upload_limit(self):
        response = self.client.post('/api/review', files={'file': ('a.docx', bytes(20 * 1024**2 + 1))},
                                    data={'instruction': '正文宋体'})
        self.assertEqual(response.status_code, 413)

    def test_override_reruns_original_and_can_be_rechecked(self):
        original = self.client.get('/api/demo').content

        def submit(data, choices):
            return self.client.post('/api/review', files={'file': ('a.docx', data)}, data={
                'instruction': self.web.DEFAULT_INSTRUCTION, 'overrides': json.dumps(choices)
            }).json()

        first = submit(original, {})['audit']
        heading = next(row for row in first['rows'] if row['role'] == 1)
        result = submit(original, {heading['id']: 0})
        self.assertTrue(result['audit']['ok'], result['audit']['errors'])
        row = next(r for r in result['audit']['rows'] if r['id'] == heading['id'])
        self.assertEqual((row['role'], row['reason']), (0, '人工复核'))
        rechecked = submit(base64.b64decode(result['docx']), {})['audit']
        self.assertTrue(rechecked['ok'], rechecked['errors'])

    def test_invalid_override_never_runs_review(self):
        with patch.object(self.web, 'review', return_value=({'ok': False}, None)) as run:
            for value in ['oops', '[]', '{"id":1.5}', '{"id":true}', '{"id":4}', '{"":0}']:
                with self.subTest(value=value):
                    response = self.client.post('/api/review', files={'file': ('a.docx', b'doc')},
                                                data={'instruction': '正文宋体', 'overrides': value})
                    self.assertEqual(response.status_code, 422)
            run.assert_not_called()

    def test_invalid_requests_are_rejected(self):
        with patch.dict(os.environ, COURSE_MODEL=''):
            for name, instruction, model in [('x.pdf', '正文宋体', False),
                                              ('x.docx', ' ', False),
                                              ('x.docx', '正文宋体', True)]:
                with self.subTest(name=name, model=model):
                    response = self.client.post('/api/review', files={'file': (name, b'doc')},
                                                data={'instruction': instruction, 'use_model': model})
                    self.assertEqual(response.status_code, 422)
