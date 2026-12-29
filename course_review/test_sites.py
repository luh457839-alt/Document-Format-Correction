"""Site selection through the browser API, with isolated storage and synthetic credentials."""
import json
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
import httpx
import pytest

from . import agent
from .test_audit import fixture
from .web import app


@pytest.fixture
def browser(tmp_path, monkeypatch):
    monkeypatch.setenv('COURSE_CHECKPOINT_DB', str(tmp_path/'site.sqlite3'))
    for key in ('COURSE_MODEL', 'COURSE_DEEPSEEK_KEY_FILE', 'COURSE_APIZN_KEY_FILE', 'COURSE_OFFLINE'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('COURSE_API_KEY', 'server-only-placeholder')
    with TestClient(app) as client:
        yield client


def profile(**changes):
    return {**dict(site_id='new', name='测试站点', base_url='https://example.invalid/gateway/v1/',
                   api_key='test-private-value', model_id='sample', temperature='0.3', timeout='34',
                   method='function_calling'), **changes}


def transport(monkeypatch, records):
    def respond(req):
        auth = req.headers['authorization']
        if req.method == 'GET':
            records.append((str(req.url), auth))
            return httpx.Response(200, json={'object':'list', 'data':[{'id':'sample'}]})
        payload = json.loads(req.content)
        name = payload['tools'][0]['function']['name']
        records.append((str(req.url), auth, name, payload['model'], payload['temperature']))
        values = {'checks':['format']} if name == 'InspectionIntent' else {'body':{'font':'宋体', 'size':12}}
        tool = dict(id='test', type='function', function=dict(name=name, arguments=json.dumps(values)))
        return httpx.Response(200, json=dict(id='test', object='chat.completion', created=1,
            model=payload['model'], choices=[dict(index=0, finish_reason='tool_calls',
            message=dict(role='assistant', content='', tool_calls=[tool]))],
            usage=dict(prompt_tokens=30, completion_tokens=10, total_tokens=40)))

    constructor = agent.ChatOpenAI

    def connect(**kwargs):
        kwargs['http_client'] = httpx.Client(transport=httpx.MockTransport(respond))
        return constructor(**kwargs)
    monkeypatch.setattr(agent, 'ChatOpenAI', connect)


def test_full_site_lifecycle_and_resuming_after_delete(browser, monkeypatch, tmp_path):
    calls = []
    transport(monkeypatch, calls)
    assert not browser.get('/api/config').json()['configured']
    assert browser.get('/api/sites').json()['sites'] == []
    assert browser.post('/api/models', data=profile(model_id='')).json()['models'] == ['sample']
    assert browser.post('/api/model-test', data=profile()).json()['ok']
    assert browser.get('/api/sites').json()['sites'] == []
    saved = browser.post('/api/sites', data=profile()).json()['site']
    assert saved['has_key'] and saved['base_url'] == 'https://example.invalid/gateway/v1'
    assert saved['timeout'] == 34 and saved['temperature'] == 0.3
    assert browser.get('/api/sites').json()['sites'] == [saved]
    selected = dict(site_id=saved['id'], provider=saved['name'], model_id='sample-2')
    assert browser.post('/api/models', data=selected).json()['models'] == ['sample']
    files = {'file': ('test.docx', fixture())}
    data = dict(selected, use_model=True, instruction='正文小四宋体')
    result = browser.post('/api/inspect', data=data, files=files).json()
    assert result['ok'] and result['provider'] == saved['name'] and result['model'] == 'sample-2'
    payload = dict(data, mode='preapprove', request_id='site-test')
    response = browser.post('/api/review', data=payload, files=files).json()
    audit = response['audit']
    assert audit['ok'] and audit['calls'] == 1 and audit['provider'] == saved['name']
    assert audit['model_site']['id'] == saved['id'] and audit['model'] == 'sample-2'
    assert calls[0] == ('https://example.invalid/gateway/v1/models', 'Bearer test-private-value')
    assert calls[-1] == ('https://example.invalid/gateway/v1/chat/completions',
                         'Bearer test-private-value', 'Rules', 'sample-2', 0.3)
    assert all(call[1]=='Bearer test-private-value' for call in calls)
    assert 'test-private-value' not in json.dumps([saved, result, audit])
    assert all(b'test-private-value' not in f.read_bytes() for f in tmp_path.rglob('*') if f.is_file())
    assert browser.delete('/api/sites/'+saved['id']).json()['ok']
    assert browser.post('/api/inspect', data=data, files=files).status_code == 409
    assert browser.post('/api/model-test', data=selected).status_code == 409
    count = len(calls)
    approved = browser.post('/api/review', data=dict(parent_id=audit['version_id'],
        decisions=json.dumps({o['id']:'approve' for o in audit['operations']}))).json()['audit']
    assert approved['ok'] and approved['reused'] and approved['calls'] == 0
    assert approved['model_site'] == audit['model_site'] and len(calls) == count


def test_separate_profiles_rotate_key_and_reject_stale_changes(browser, monkeypatch):
    calls = []
    transport(monkeypatch, calls)
    site = browser.post('/api/sites', data=profile()).json()['site']
    edit = profile(site_id=site['id'], api_key='', name='改名')
    changed = dict(edit, base_url='https://other.invalid/v1')
    for path in ('/api/sites', '/api/model-test', '/api/models'):
        assert browser.post(path, data=changed).status_code == 422
    assert not calls
    saved = browser.post('/api/sites', data=edit).json()['site']
    assert saved['id'] != site['id']
    assert browser.post('/api/sites', data=edit).status_code == 409
    assert browser.post('/api/model-test', data={'site_id':saved['id']}).json()['ok']
    assert calls[-1][1] == 'Bearer test-private-value'
    changed['site_id'] = saved['id']
    uploaded = {'key_file':('key.txt', b'\xef\xbb\xbfsecret-new-provider\n', 'text/plain')}
    switched = browser.post('/api/sites', data=changed, files=uploaded).json()['site']
    assert browser.post('/api/models', data={'site_id':switched['id']}).status_code == 200
    assert calls[-1] == ('https://other.invalid/v1/models', 'Bearer secret-new-provider')
    assert browser.get('/api/sites').json()['sites'] == [switched]
    assert browser.post('/api/model-test', data={'site_id':switched['id'], 'provider':'stale'}).status_code == 409


@pytest.mark.parametrize('invalid', [dict(base_url='https://u:private@example.invalid/v1'),
    dict(base_url='https://example.invalid/v1?key=private'), dict(base_url='http://not-local.invalid'),
    dict(base_url='ftp://example.invalid'), dict(base_url=''), dict(base_url='https://example.invalid/v1#fragment'),
    dict(temperature='nan'), dict(timeout='0'), dict(method='bad'), dict(model_id='sk-placeholder'),
    dict(name='sk-placeholder'), dict(api_key='secret value'), dict(api_key=''), dict(site_id='default'),
    dict(name='test-private-value'), dict(base_url='https://example.invalid/v1/test-private-value')])
def test_invalid_configuration_does_not_echo_secrets(browser, invalid):
    r = browser.post('/api/sites', data=profile(**invalid))
    assert r.status_code == 422
    assert 'private' not in r.text and 'sk-placeholder' not in r.text
    assert browser.get('/api/sites').json()['sites'] == []


def test_no_key_local_presets_and_startup_isolation(browser, monkeypatch):
    monkeypatch.setenv('COURSE_MODEL','deepseek-flash')
    monkeypatch.setenv('COURSE_DEEPSEEK_KEY_FILE','private/unreadable')
    first = browser.get('/api/sites').json()['sites'][0]
    assert first['id'] == 'default' and first['has_key'] and 'private' not in str(first)
    assert browser.delete('/api/sites/default').status_code == 422
    assert browser.post('/api/models', data=profile(site_id='default')).status_code == 422
    assert browser.post('/api/sites', data=profile(), headers={'Origin':'https://elsewhere.invalid'}).status_code == 403
    calls = []
    transport(monkeypatch, calls)
    site = browser.post('/api/sites', data=profile(api_key='', base_url='http://127.0.0.1:8787/v1')).json()['site']
    assert not site['has_key']
    assert browser.post('/api/models', data={'site_id':site['id']}).status_code == 200
    assert calls[0][1] != 'Bearer server-only-placeholder'
    monkeypatch.setenv('COURSE_OFFLINE','1')
    assert browser.get('/api/sites').json()['offline']
    assert browser.post('/api/models', data={'site_id':site['id']}).status_code == 403


def test_concurrent_edits_have_a_single_winner(browser):
    site = browser.post('/api/sites', data=profile()).json()['site']
    def save(number):
        return browser.post('/api/sites', data=profile(site_id=site['id'], name=str(number))).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(save, range(2))) == [200,409]
    assert len(browser.get('/api/sites').json()['sites']) == 1


def test_without_os_protection_forget_key_after_restart(browser, monkeypatch):
    from . import sites
    monkeypatch.setattr(sites, 'PERSISTENT_KEYS', False)
    monkeypatch.setattr(sites, '_session_keys', {})
    site = browser.post('/api/sites', data=profile()).json()['site']
    assert browser.get('/api/sites').json()['sites'][0]['has_key']
    sites._session_keys.clear()
    assert not browser.get('/api/sites').json()['sites'][0]['has_key']
    assert browser.post('/api/model-test', data={'site_id':site['id']}).status_code == 422
