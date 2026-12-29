import base64
import json
import os
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient


class ReviewPageTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, COURSE_CHECKPOINT_DB=str(Path(folder) / 'review.db')))
        from course_review import web
        self.web = web
        self.client = TestClient(self.web.app)
        self.addCleanup(self.client.close)

    def test_demo_review_is_offline_even_when_model_is_configured(self):
        page = self.client.get('/')
        self.assertIn('课程设计报告', page.text)
        self.assertEqual(self.client.get('/static/app.js').status_code, 200)
        self.assertEqual(self.client.get('/static/style.css').status_code, 200)
        with patch.dict(os.environ, COURSE_MODEL='local-model', COURSE_DEEPSEEK_KEY_FILE='', COURSE_APIZN_KEY_FILE=''):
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
            run.assert_called_once_with(b'doc', '正文宋体', use_model=False, interactive=True)
            with patch.dict(os.environ, COURSE_PREFER_ONLINE='0'):
                self.assertFalse(self.client.get('/api/config').json()['prefer_online'])

    def test_failed_gate_blocks_output_and_retains_audit(self):
        audit = {'ok': False, 'gates': {'fingerprint': False}, 'errors': ['内容变化']}
        with patch.object(self.web, 'review', return_value=(audit, b'unsafe')) as run:
            result = self.client.post('/api/review', files={'file': ('a.docx', b'doc')},
                                      data={'instruction': '正文宋体'}).json()
        run.assert_called_once_with(b'doc', '正文宋体', use_model=False, interactive=True)
        self.assertEqual(result, {'audit': audit, 'docx': None})

    def test_explicit_opt_in(self):
        with patch.dict(os.environ, COURSE_MODEL='test'), patch.object(
            self.web, 'review', return_value=({'ok': False}, None)
        ) as run:
            self.client.post('/api/review', files={'file': ('a.docx', b'doc')},
                             data={'instruction': '正文宋体', 'use_model': True})
        run.assert_called_once_with(b'doc', '正文宋体', use_model=True, interactive=True)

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

    def test_template_only_partial_and_waiting_download(self):
        files = {'file': ('a.docx', b'original'), 'template': ('模板.DOCX', b'styles')}
        for status, content in [('partial', b'repaired'), ('waiting', b'original')]:
            audit = {'ok': True, 'status': status, 'pending': [{'id': 'p1', 'field': 'role'}]}
            with self.subTest(status=status), patch.object(self.web, 'review', return_value=(audit, content)) as run, \
                    patch.object(self.web.versions, 'save', return_value=audit):
                response = self.client.post('/api/review', files=files)
                self.assertEqual(response.status_code, 200)
                run.assert_called_once_with(b'original', '', use_model=False, interactive=True, template=b'styles')
                self.assertEqual(base64.b64decode(response.json()['docx']), content)
                self.assertEqual(response.json()['audit'], audit)

    def test_template_and_user_requirements_resume_with_choices(self):
        files = {'file': ('a.docx', b'original'), 'template': ('tpl.docx', b'styles')}
        data = {'instruction': ' 正文宋体 ', 'resume_id': 'test-id',
                'overrides': '{"p1":0,"p2":-1}', 'numbers': '{"p3":"1.1.2","p4":""}'}
        with patch.object(self.web, 'review', return_value=({'ok': False}, None)) as run:
            response = self.client.post('/api/review', files=files, data=data)
            self.assertEqual(response.status_code, 200)
            run.assert_called_once_with(b'original', '正文宋体', template=b'styles', use_model=False, interactive=True,
                                        overrides={'p1': 0, 'p2': -1}, resume_id='test-id',
                                        numbers={'p3': '1.1.2', 'p4': ''})

    def test_invalid_template_or_numbers_never_reach_workflow(self):
        with patch.object(self.web, 'review', return_value=({'ok': False}, None)) as run:
            for template, numbers in [(('tpl.doc', b'x'), '{}'), (('tpl.docx', b''), '{}'),
                                      (('tpl.docx', b'x'), '{"p":1}'), (('tpl.docx', b'x'), '[]'),
                                      (('tpl.docx', b'x'), '{"p":"1..2"}')]:
                response = self.client.post('/api/review', files={'file': ('a.docx', b'x'), 'template': template},
                                            data={'instruction': '正文宋体', 'numbers': numbers})
                self.assertEqual(response.status_code, 422)
            run.assert_not_called()

    def test_manual_number_resumes_same_template_review(self):
        from course_review.test_incremental import numbered
        from course_review.test_specification import _sample

        files = {'file': ('a.docx', numbered()), 'template': ('样式.docx', _sample())}
        data = {'instruction': '正文四号宋体，三级标题小四黑体，三级标题使用连续编号'}
        initial = self.client.post('/api/review', files=files, data=data).json()
        audit = initial['audit']
        self.assertTrue(initial['docx'], audit['errors'])
        self.assertEqual(audit['status'], 'partial')
        self.assertTrue(any(c['target'] == '0' and c['field'] == 'size' for c in audit['conflicts']))
        key = next(row['id'] for row in audit['rows'] if row['text'] == '扩展')
        decisions = {item['id']: '' for item in audit['pending'] if item['field'] == 'numbering'}
        self.assertIn(key, decisions)
        decisions[key] = '1.1.4'
        data.update(resume_id=audit['resume_id'], numbers=json.dumps(decisions))
        resumed = self.client.post('/api/review', files=files, data=data).json()
        self.assertTrue(resumed['docx'], resumed['audit']['errors'])
        self.assertTrue(resumed['audit']['reused'])
        self.assertFalse(resumed['audit']['pending'])
        self.assertEqual(resumed['audit']['number_additions'][key].strip(), '1.1.4')
