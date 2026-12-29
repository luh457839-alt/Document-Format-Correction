import base64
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
        with patch.dict(os.environ, COURSE_MODEL='private-model'):
            config = self.client.get('/api/config').json()
            self.assertIs(config['configured'], True)
            self.assertNotIn('private-model', str(config))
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

    def test_invalid_requests_are_rejected(self):
        with patch.dict(os.environ, COURSE_MODEL=''):
            for name, instruction, model in [('x.pdf', '正文宋体', False),
                                              ('x.docx', ' ', False),
                                              ('x.docx', '正文宋体', True)]:
                with self.subTest(name=name, model=model):
                    response = self.client.post('/api/review', files={'file': (name, b'doc')},
                                                data={'instruction': instruction, 'use_model': model})
                    self.assertEqual(response.status_code, 422)
