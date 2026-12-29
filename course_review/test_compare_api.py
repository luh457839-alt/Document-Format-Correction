from base64 import b64decode
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

from .test_audit import fixture
from .web import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('COURSE_CHECKPOINT_DB',str(tmp_path/'ui.sqlite3'))
    with TestClient(app) as api:
        yield api


def submit(client, **params):
    return client.post('/api/review', files={'file':('sample.docx',fixture())},
                       data={'instruction':'正文宋体小四',**params}).json()['audit']


def test_preview_is_read_only(client):
    raw = fixture()
    preview = client.post('/api/preview',files={'file':('source.docx',raw)})
    assert preview.status_code == 200
    rows = preview.json()['rows']
    assert len(rows) == 3 and all(not row['changes'] for row in rows)
    assert client.get('/api/versions').json()['versions'] == []
    assert client.post('/api/preview',files={'file':('broken.docx',b'broken')}).status_code == 422
    example = client.get('/api/example').json()
    assert any(row['changes'] for row in example['rows'])
    assert any((r['after'] or {}).get('kind')=='image' for r in example['rows'])
    assert sha256(client.get('/api/example/source').content).hexdigest() == example['before']['sha256']


def test_compare_versions_validates_document_and_preserves_approval(client):
    a=submit(client)
    b=submit(client, mode='inspect')
    path='/api/versions/'+a['version_id']
    result=client.get(path+'/compare').json()
    assert result['before']['version']==0 and result['after']['version']==1
    assert result['before']['sha256']==a['input_sha256']
    assert result['after']['sha256']==a['output_sha256']
    assert len(result['versions'])==2
    body=result['rows'][-1]
    assert body['target']==a['rows'][-1]['id']
    assert 'size' in [i['field'] for i in body['changes']]
    assert body['before']['text']==body['after']['text']
    assert client.get(path+'/compare',params={'base':b['version_id']}).status_code==409
    assert client.get(path+'/revisions',params={'base':b['version_id']}).status_code==409
    assert client.get(path+'/compare',params={'base':'unknown'}).status_code==404
    same=client.get(path+'/compare',params={'base':a['version_id']}).json()
    assert not any(row['changes'] for row in same['rows'])
    assert client.get(path+'/revisions',params={'base':a['version_id']}).status_code==409
    assert len(client.get('/api/versions').json()['versions'])==4


def test_exports_use_saved_versions_only(client,monkeypatch):
    from . import native
    a=submit(client)
    path='/api/versions/'+a['version_id']
    monkeypatch.setattr(native,'capabilities',lambda:dict(word=True,pdf=True,engine='Word'))
    def revisions(before,after):
        assert sha256(before).hexdigest()==a['input_sha256']
        assert sha256(after).hexdigest()==a['output_sha256']
        return b'revisions'
    monkeypatch.setattr(native,'compare',revisions)
    download=client.get(path+'/revisions')
    assert download.status_code==200 and download.content==b'revisions'
    assert 'attachment' in download.headers['content-disposition']
    monkeypatch.setattr(native,'capabilities',lambda:dict(word=False,pdf=False,engine=''))
    assert client.get(path+'/revisions').status_code==503
    assert client.get(path+'/pages').status_code==503
    assert client.get(path+'/compare').status_code==200
    assert sha256(b64decode(client.get(path).json()['docx'])).hexdigest()==a['output_sha256']
