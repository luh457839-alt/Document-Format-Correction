from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from threading import Event

from docx import Document
import pytest
from fastapi.testclient import TestClient

from . import web
from .test_audit import fixture


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('COURSE_CHECKPOINT_DB', str(tmp_path/'session.sqlite3'))
    with TestClient(web.app) as session:
        yield session


def test_save_manual_changes_atomically(client):
    raw=fixture()
    files={'file':('原件.docx', raw)}
    target='00000003'
    changes=[dict(target=target, field='size', value=15, start=0, end=2, selected_text='这是')]
    request=dict(changes=json.dumps(changes), digest=sha256(raw).hexdigest())
    bad=client.post('/api/manual',files=files,data=dict(request,digest='mismatch'))
    assert bad.status_code==409
    assert not client.get('/api/versions').json()['versions']
    saved=client.post('/api/manual',files=files,data=request).json()
    assert saved['audit']['ok'], saved
    doc=Document(BytesIO(b64decode(saved['docx'])))
    assert doc.paragraphs[2].runs[0].text=='这是'
    assert doc.paragraphs[2].runs[0].font.size.pt==15
    assert doc.paragraphs[2].runs[1].font.size.pt==10
    audit=saved['audit']
    req=dict(changes=json.dumps([dict(target=target,field='align',value='right')]),
             parent_id=audit['version_id'],digest=audit['output_sha256'])
    again=client.post('/api/manual',data=req).json()
    assert again['audit']['parent_id']==audit['version_id'] and again['audit']['version']==2
    altered=Document(BytesIO(b64decode(again['docx'])))
    assert altered.paragraphs[2].runs[0].font.size.pt==15 and int(altered.paragraphs[2].alignment)==2
    restored=client.post('/api/versions/'+audit['original_version_id']+'/restore',
                         json=dict(parent_id=again['audit']['version_id'])).json()
    assert b64decode(restored['docx'])==raw


def test_busy_snapshot_cannot_be_written(client,monkeypatch):
    raw=fixture()
    files={'file':('测试.docx',raw)}
    started,release=Event(),Event()
    def pause(*args,**kwargs):
        started.set()
        release.wait(15)
        return dict(ok=False,errors=['故障注入']),None
    monkeypatch.setattr(web,'review',pause)
    with ThreadPoolExecutor() as pool:
        call=pool.submit(client.post,'/api/review',files=files,data=dict(instruction='正文五号'))
        try:
            assert started.wait(8)
            locked=client.post('/api/manual',files=files,data=dict(changes='[]',digest=sha256(raw).hexdigest()))
            assert locked.status_code==409
        finally:
            release.set()
        assert call.result().status_code==200
    assert client.post('/api/manual',files=files,data=dict(changes='[]',digest=sha256(raw).hexdigest())).status_code==422


def test_inspection_reads_output_and_creates_no_version(client):
    raw=fixture()
    a=client.post('/api/review',files={'file':('题目.docx',raw)},data={'instruction':'正文五号'}).json()['audit']
    r=client.post('/api/inspect',data={'version_id':a['version_id'],'instruction':'检查正文是否为小四宋体',
                                     'scope':json.dumps({'type':'all'})})
    assert r.status_code==200
    assert r.json()['input_sha256']==a['output_sha256'] and r.json()['findings']
    assert len(client.get('/api/versions').json()['versions'])==2


def _manual_request(raw, *, request_id='save-1', field='size', value=15, parent_id=None):
    change = dict(target='00000003', field=field, value=value)
    data = dict(changes=json.dumps([change]), digest=sha256(raw).hexdigest(), request_id=request_id)
    if parent_id:
        data['parent_id'] = parent_id
        return dict(data=data)
    return dict(files={'file': ('审查文档.docx', raw)}, data=data)


def test_manual_retry_cache_binds_operations(client, monkeypatch):
    from . import manual

    raw = fixture()
    initial = _manual_request(raw)
    first = client.post('/api/manual', **initial).json()
    assert first['audit']['ok']
    monkeypatch.setattr(manual, 'apply_manual', lambda *a: pytest.fail('unexpected second materialization'))
    again = client.post('/api/manual', **initial)
    assert again.json() == first
    different = _manual_request(raw)
    ops = json.loads(different['data']['changes'])
    different['data']['changes'] = json.dumps([*ops, *ops])
    assert client.post('/api/manual', **different).status_code == 409
    assert len(client.get('/api/versions').json()['versions']) == 2


@pytest.mark.parametrize('send_file', [True, False])
def test_automatic_review_after_manual_starts_from_current_saved_bytes(client, send_file):
    raw = fixture()
    manual = client.post('/api/manual', **_manual_request(raw)).json()
    saved = b64decode(manual['docx'])
    parent = manual['audit']['version_id']
    request = dict(parent_id=parent, instruction='一级标题居中', request_id='review-new-source')
    files = {'file': ('审查文档.docx', saved)} if send_file else None
    response = client.post('/api/review', files=files, data=request)
    assert response.status_code == 200, response.text[:300]
    reviewed = response.json()
    audit = reviewed['audit']
    assert audit['ok'] and not audit['reused']
    assert audit['input_sha256'] == sha256(saved).hexdigest()
    assert audit['source_version_id'] == parent
    assert audit['document_id'] != manual['audit']['document_id']
    source = client.get('/api/versions/' + audit['original_version_id']).json()
    assert b64decode(source['docx']) == saved
    assert client.post('/api/review', files=files, data=request).json() == reviewed
    assert client.post('/api/review', files={'file': ('原件.docx', raw)}, data=request).status_code == 409
    assert client.post('/api/review', data=dict(parent_id=parent, resume_id='stale')).status_code == 409


def test_restore_manual_revision_never_borrows_automatic_resume(client):
    raw = fixture()
    first = client.post('/api/review', files={'file': ('报告.docx', raw)},
                        data={'instruction': '正文小四'}).json()
    parent = first['audit']['version_id']
    assert first['audit']['resume_id']
    request = _manual_request(b64decode(first['docx']), parent_id=parent)
    manual = client.post('/api/manual', **request).json()
    mid = manual['audit']['version_id']
    assert manual['audit']['manual_base_sha256'] == first['audit']['output_sha256']
    undo = client.post(f'/api/versions/{parent}/restore', json=dict(parent_id=mid)).json()
    assert undo['audit']['resume_id'] == first['audit']['resume_id']
    redo = client.post(f'/api/versions/{mid}/restore',
                       json=dict(parent_id=undo['audit']['version_id'])).json()
    assert redo['audit']['mode'] == 'manual' and not redo['audit']['resume_id']
    assert not redo['audit']['reused']
    assert manual['docx'] == redo['docx']
    new = client.post('/api/review', data=dict(parent_id=redo['audit']['version_id'])).json()
    assert new['audit']['input_sha256'] == manual['audit']['output_sha256']
    assert not new['audit']['reused']


def test_manual_save_rejects_inconsistent_audit_input(client, monkeypatch):
    from . import manual

    real = manual.apply_manual

    def mismatched(*args):
        audit, output = real(*args)
        audit['input_sha256'] = 'stale'
        return audit, output

    monkeypatch.setattr(manual, 'apply_manual', mismatched)
    response = client.post('/api/manual', **_manual_request(fixture()))
    assert response.status_code == 409
    assert not client.get('/api/versions').json()['versions']


def test_same_document_locked_across_versions(client, monkeypatch):
    from . import manual

    initial = client.post('/api/manual', **_manual_request(fixture())).json()
    audit = initial['audit']
    parent = audit['version_id']
    started, release = Event(), Event()
    actual = manual.apply_manual

    def waiting(*args):
        started.set()
        release.wait(12)
        return actual(*args)

    monkeypatch.setattr(manual, 'apply_manual', waiting)
    request = _manual_request(b64decode(initial['docx']), request_id='save2', value=14, parent_id=parent)
    with ThreadPoolExecutor() as pool:
        saving = pool.submit(client.post, '/api/manual', **request)
        try:
            assert started.wait(8)
            assert client.post('/api/manual', **request).status_code == 409
            assert client.post('/api/review', data=dict(parent_id=parent)).status_code == 409
            undo = client.post('/api/versions/' + audit['original_version_id'] + '/restore',
                               json=dict(parent_id=parent))
            assert undo.status_code == 409
        finally:
            release.set()
        assert saving.result().status_code == 200


def test_manual_failure_never_advances_version_and_retries_are_safe(client):
    first = client.post('/api/manual', **_manual_request(fixture())).json()
    parent = first['audit']['version_id']
    data = b64decode(first['docx'])
    bad = _manual_request(data, request_id='next', value=200, parent_id=parent)
    assert client.post('/api/manual', **bad).status_code == 422
    assert len(client.get('/api/versions').json()['versions']) == 2
    saved = client.get('/api/versions/' + parent).json()
    assert saved['docx'] == first['docx'] and saved['failures'][0]['mode'] == 'manual'
    good = _manual_request(data, request_id='next', value=14, parent_id=parent)
    second = client.post('/api/manual', **good).json()
    assert second['audit']['version'] == 2
    assert client.post('/api/manual', **good).json() == second
    assert len(client.get('/api/versions').json()['versions']) == 3


def test_stored_manual_hash_guard_and_restore(client):
    from . import versions

    first = client.post('/api/manual', **_manual_request(fixture())).json()['audit']
    parent = versions.load(first['version_id'])
    with pytest.raises(ValueError, match='基础版本'):
        versions.save(parent['original'], None, parent['instruction'], False, parent['filename'],
                      dict(first, manual_base_sha256='other'), parent['output'], first['version_id'])
    restore_url = '/api/versions/' + first['original_version_id'] + '/restore'
    restore_request = {'parent_id': first['version_id']}
    restored = client.post(restore_url, json=restore_request).json()
    assert client.post(restore_url, json=restore_request).json() == restored
    assert restored['audit']['resume_id'] is None
    assert restored['audit']['output_sha256'] == first['input_sha256']


def test_manual_and_review_ids_cannot_collide(client):
    raw = fixture()
    client.post('/api/manual', **_manual_request(raw, request_id='common'))
    response = client.post('/api/review', files={'file': ('审查文档.docx', raw)},
                           data=dict(instruction='正文五号', request_id='common'))
    assert response.status_code == 409
    assert len(client.get('/api/versions').json()['versions']) == 2


@pytest.mark.parametrize('resend', [False, True])
def test_review_manual_snapshot_can_drop_template(client, resend):
    template = Document()
    template.add_paragraph('正文小四宋体')
    buffer = BytesIO()
    template.save(buffer)
    raw_template = buffer.getvalue()
    first = client.post('/api/review', files={'file': ('课程.docx', fixture()),
                                              'template': ('模板.docx', raw_template)},
                        data={'instruction': '正文小四'}).json()
    assert first['audit']['ok'], first['audit']['errors']
    req = _manual_request(b64decode(first['docx']), parent_id=first['audit']['version_id'])
    saved = client.post('/api/manual', **req).json()
    record = client.get('/api/versions/' + saved['audit']['version_id']).json()
    assert record['has_template'] and record['audit']['mode'] == 'manual'
    row = record['audit']['rows'][2]
    assert row['id'] == '00000003' and row['issues'] == ['size'] and row['reason'] == '手动修改'
    files = {'file': ('手动稿.docx', b64decode(saved['docx']))} if resend else None
    review = client.post('/api/review', files=files,
                         data={'parent_id': saved['audit']['version_id'], 'instruction': '正文五号'}).json()
    assert review['audit']['ok'], review['audit']['errors']
    expected = None if resend else sha256(raw_template).hexdigest()
    assert review['audit']['template_sha256'] == expected


def test_manual_initial_snapshot_audit(client):
    raw = fixture()
    payload = client.post('/api/manual', **_manual_request(raw)).json()
    assert payload['audit']['ok']
    record = client.get('/api/versions/' + payload['audit']['version_id']).json()
    assert record['audit'] == payload['audit']
    audit = record['audit']
    assert audit['input_sha256'] == audit['manual_base_sha256'] == sha256(raw).hexdigest()
    assert audit['output_sha256'] == sha256(b64decode(record['docx'])).hexdigest()
    assert audit['mode'] == 'manual' and audit['rows'][2]['issues'] == ['size']
    assert audit['operations'][0]['actual'] == 15
    original = client.get('/api/versions/' + audit['original_version_id']).json()
    assert b64decode(original['docx']) == raw
    assert not original['audit']['resume_id']
