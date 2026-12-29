from base64 import b64decode
from hashlib import sha256
import json

import pytest
from fastapi.testclient import TestClient

from .test_audit import fixture
from .web import app


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv('COURSE_CHECKPOINT_DB', str(tmp_path/'test.sqlite3'))
    with TestClient(app) as api:
        yield api


def test_http_branch_restore_and_reject(client):
    raw = fixture()
    r=client.post('/api/review', files={'file':('demo.docx',raw)}, data={'instruction':'一级标题黑体三号，正文宋体小四'})
    a=r.json()['audit']
    assert a['mode']=='hybrid' and a['approval_count']
    base = a['original_version_id']
    assert b64decode(client.get('/api/versions/'+base).json()['docx']) == raw
    choices={op['id']:'approve' for op in a['operations']}
    approved=client.post('/api/review', data={'parent_id':a['version_id'],'decisions':json.dumps(choices)}).json()
    b=approved['audit']
    assert b['reused'] and b['calls']==0 and b['version']==2 and b['output_sha256']!=a['output_sha256']
    original=client.post('/api/versions/'+base+'/restore',json={'parent_id':b['version_id']}).json()
    assert b64decode(original['docx'])==raw and original['audit']['version']==3
    assert original['audit']['output_sha256']==sha256(raw).hexdigest()
    again=client.post('/api/versions/'+b['version_id']+'/restore',json={'parent_id':original['audit']['version_id']}).json()
    assert again['docx']==approved['docx'] and again['audit']['restored_from']==b['version_id']
    response=client.post('/api/review', data={'parent_id':b['version_id'],'decisions':'{"fake":"approve"}'}).json()
    assert not response['audit']['ok'] and response['docx'] is None
    versions=client.get('/api/versions').json()['versions']
    assert [v['version'] for v in versions]==[4,3,2,1,0]
    assert client.get('/api/versions/'+base).json()['failures']
    source=client.get('/api/versions/'+b['version_id']+'/source').json()
    assert b64decode(source['file'])==raw and source['template'] is None
    assert client.get('/api/versions/unknown').status_code==404


def test_new_source_rejected_for_parent_and_no_hidden_unsafe_policy(client):
    raw=fixture()
    r=client.post('/api/review',files={'file':('a.docx',raw)},data={'instruction':'正文五号','mode':'inspect'}).json()
    assert r['audit']['status']=='inspected' and b64decode(r['docx'])==raw
    parent=r['audit']['version_id']
    assert client.post('/api/review',files={'file':('a.docx',raw+b'X')},data={'parent_id':parent}).status_code==409
    assert client.post('/api/review',data={'parent_id':parent,'mode':'benchmark'}).status_code==422
    assert client.post('/api/review',data={'parent_id':parent,'edits':'[]'}).status_code==422



def test_request_retry_uses_same_version_before_rerunning_model(client, monkeypatch):
    from . import web
    raw=fixture()
    args=dict(files={'file':('a.docx',raw)}, data={'instruction':'正文五号','request_id':'same-request'})
    first=client.post('/api/review', **args).json()
    assert first['audit']['ok']
    monkeypatch.setattr(web, 'review', lambda *a,**kw: pytest.fail('不应重新执行已保存请求'))
    retry=client.post('/api/review', **args).json()
    assert retry['docx']==first['docx'] and retry['audit']['version_id']==first['audit']['version_id']
    args['data']['mode']='inspect'
    assert client.post('/api/review', **args).status_code==409


def test_gate_failure_retains_recoverable_version_and_failed_operations(client,monkeypatch):
    from . import workflow
    first=client.post('/api/review',files={'file':('a.docx',fixture())},data={'instruction':'正文五号'}).json()
    parent=first['audit']['version_id']
    monkeypatch.setattr(workflow,'verify',lambda *a,**kw: dict(fingerprint=False,effective=False,errors=['模拟图片丢失']))
    failed=client.post('/api/review',data={'parent_id':parent}).json()
    assert failed['docx'] is None and failed['audit']['attempts']==3
    assert any(op['status']=='failed' for op in failed['audit']['operations'])
    previous=client.get('/api/versions/'+parent).json()
    assert previous['docx']==first['docx'] and previous['failures'][0]['attempts']==3
