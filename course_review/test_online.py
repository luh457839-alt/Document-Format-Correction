"""HTTP contract tests with synthetic data. No real key or external service."""
import argparse
import json
from hashlib import sha256

import httpx
import pytest
from fastapi.testclient import TestClient

from . import agent
from .benchmark import samples
from .web import app


@pytest.fixture
def official(tmp_path, monkeypatch):
    monkeypatch.setenv('COURSE_CHECKPOINT_DB', str(tmp_path/'mock.sqlite3'))
    monkeypatch.delenv('COURSE_APIZN_KEY_FILE', raising=False)
    file = tmp_path / 'key.txt'
    file.write_text('sk-' + 'placeholder', encoding='utf-8-sig')
    monkeypatch.setenv('COURSE_DEEPSEEK_KEY_FILE', str(file))
    monkeypatch.setenv('COURSE_PREFER_ONLINE', '1')
    monkeypatch.setenv('COURSE_BASE_URL', 'https://unused.invalid')
    monkeypatch.setenv('COURSE_MODEL', 'deepseek-flash')
    monkeypatch.setenv('COURSE_METHOD', 'function_calling')
    return TestClient(app)


def use_transport(monkeypatch, reply):
    constructor = agent.ChatOpenAI
    client = httpx.Client(transport=httpx.MockTransport(reply))
    monkeypatch.setattr(agent, 'ChatOpenAI', lambda **kwargs: constructor(http_client=client, **kwargs))


def test_model_settings_probe_and_scoped_choice(official, monkeypatch):
    models = []

    def respond(req):
        if req.method == 'GET':
            return httpx.Response(200, json={'object': 'list', 'data': [
                {'id': 'sample-2'}, {'id': 'sk-placeholder'}, {'id': 'sample-2'}]})
        payload = json.loads(req.content)
        models.append(payload['model'])
        name = payload['tools'][0]['function']['name']
        values = {'checks': ['format']} if name == 'InspectionIntent' else {'body': {'font': '宋体', 'size': 12}}
        tool = dict(id='test', type='function', function=dict(name=name, arguments=json.dumps(values)))
        return httpx.Response(200, json=dict(id='test', object='chat.completion', created=1,
            model=payload['model'], choices=[dict(index=0, finish_reason='tool_calls',
            message=dict(role='assistant', content='', tool_calls=[tool]))],
            usage=dict(prompt_tokens=30, completion_tokens=10, total_tokens=40)))

    use_transport(monkeypatch, respond)
    assert official.get('/api/models').json()['models'] == ['sample-2']
    settings = dict(model_id='sample-2', provider='DeepSeek')
    result = official.post('/api/model-test', data=settings).json()
    assert result['ok'] and result['tokens'] == 40 and result['calls'] == 1
    assert official.get('/api/versions').json()['versions'] == []
    assert official.get('/api/config').json()['model'] == 'deepseek-flash'
    from .test_audit import fixture
    files = {'file': ('test.docx', fixture())}
    data = dict(settings, use_model=True, instruction='正文小四宋体')
    inspected = official.post('/api/inspect', data=data, files=files).json()
    assert inspected['ok'] and inspected['model'] == settings['model_id']
    payload = dict(data, request_id='model-settings-1', mode='inspect')
    reviewed = official.post('/api/review', data=payload, files=files).json()['audit']
    assert reviewed['ok'] and reviewed['model'] == settings['model_id']
    assert official.post('/api/review', data=dict(payload, model_id='other'), files=files).status_code == 409
    assert official.post('/api/inspect', data=dict(data, provider='APIZN'), files=files).status_code == 409
    assert official.post('/api/model-test', data={'model_id': 'sk-placeholder'}).status_code == 422
    assert models == ['sample-2'] * 3


def test_probe_checks_actual_prediction_and_file_failure(official, monkeypatch):
    def wrong_answer(req):
        tool = dict(id='test', type='function', function=dict(name='Rules', arguments='{"body":{"size":9}}'))
        return httpx.Response(200, json=dict(id='test', object='chat.completion', created=1,
            model='deepseek-flash', choices=[dict(index=0, finish_reason='tool_calls',
            message=dict(role='assistant', content='', tool_calls=[tool]))]))
    use_transport(monkeypatch, wrong_answer)
    report = official.post('/api/model-test').json()
    assert not report['ok'] and report['calls'] == 1
    monkeypatch.setenv('COURSE_DEEPSEEK_KEY_FILE', 'private-nonexistent-key-path')
    failed = official.post('/api/model-test').json()
    assert not failed['ok'] and 'private-' not in json.dumps(failed)


def test_remember_only_server_reference_and_offline_override(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    key = tmp_path / 'key.txt'
    key.write_text('sk-placeholder', encoding='utf-8')
    variables = ('COURSE_MODEL', 'COURSE_PREFER_ONLINE', 'COURSE_APIZN_KEY_FILE', 'COURSE_BASE_URL', 'OPENAI_BASE_URL',
                 'COURSE_DEEPSEEK_KEY_FILE', 'COURSE_METHOD')
    for name in variables:
        monkeypatch.setenv(name, '')

    def launch(*args):
        monkeypatch.setattr('sys.argv', ['review', *args])
        return agent.configure_provider(argparse.ArgumentParser(), web=True)

    launch('--apizn-key-file', str(key), '--save-model-config', '--model', 'sample-2')
    saved = tmp_path/'output/course_review.model.json'
    assert 'sk-placeholder' not in saved.read_text('utf-8')
    launch('--offline')
    assert not agent.os.environ.get('COURSE_MODEL')
    launch('--model', 'sample-3')
    assert agent.Adviser().model == 'sample-3' and agent.Adviser().provider == 'APIZN'
    launch('--offline')
    launch()
    assert agent.Adviser().model == 'sample-2'
    assert agent.Adviser().provider == 'APIZN'
    launch('--deepseek-key-file', str(key))
    assert agent.Adviser().provider == 'DeepSeek'
    launch('--offline')
    key.unlink()
    launch()
    assert not agent.os.environ.get('COURSE_MODEL')


def test_official_web_tool_calls(official, monkeypatch):
    stages = []
    def respond(request):
        assert str(request.url) == 'https://api.deepseek.com/chat/completions'
        data = json.loads(request.content)
        assert data['thinking']['type'] == 'disabled'
        tool = data['tools'][0]['function']
        assert data['model'] == 'deepseek-flash'
        stages.append(tool['name'])
        if tool['name'] == 'Rules':
            answer = {'body': {'size': 12}}
        else:
            windows = json.loads(data['messages'][-1]['content'])
            assert all(len(w['prev']) <= 2 and len(w['following']) <= 2 for w in windows)
            answer = {w['id']: w['level'] for w in windows}
        call = {'id': 'test', 'type': 'function', 'function': {'name': tool['name'], 'arguments': json.dumps(answer)}}
        return httpx.Response(200, json=dict(id='test', object='chat.completion', created=1,
            model=data['model'], choices=[dict(index=0, finish_reason='tool_calls',
            message=dict(role='assistant', content='', tool_calls=[call]))],
            usage=dict(prompt_tokens=30, completion_tokens=10, total_tokens=40)))
    use_transport(monkeypatch, respond)
    doc, _ = list(samples(12, 2))[1]
    payload = official.post('/api/review', files={'file': ('demo.docx', doc)},
                            data={'instruction': '正文小四', 'use_model': True}).json()
    audit = payload['audit']
    assert audit['ok'], audit['errors']
    assert stages == ['Rules', 'ParagraphRoles']
    assert audit['tokens'] == 80 and audit['input_sha256'] == sha256(doc).hexdigest()
    assert audit['rules'] == {'0': {'size': 12}}
    assert 'placeholder' not in json.dumps(audit)


def test_402_blocks_download_and_hides_error_body(official, monkeypatch):
    use_transport(monkeypatch, lambda req: httpx.Response(402, json={'error': {'message': 'private message'}}))
    data = official.post('/api/review', files={'file': ('report.docx', official.get('/api/demo').content)},
                         data={'instruction':'正文小四', 'use_model': True}).json()
    assert '402' in data['audit']['errors'][0] and 'private message' not in json.dumps(data)
    assert data['docx'] is None and not data['audit']['ok']
    assert data['audit']['calls'] == 1 and data['audit']['tokens'] is None


def test_403_sanitizes_balance_error_for_scoped_review(official, monkeypatch):
    use_transport(monkeypatch, lambda req: httpx.Response(403, json={
        'error': {'message': 'check balance private message', 'type': 'forbidden'}}))
    result = official.post('/api/inspect', files={'file': ('report.docx', official.get('/api/demo').content)},
                           data={'instruction': '检查正文小四', 'use_model': True}).json()
    assert not result['ok'] and result['tokens'] is None
    assert '403' in result['summary'] and '余额' in result['summary']
    assert 'private message' not in json.dumps(result)


def test_online_benchmark_stops_on_provider_failure(official, monkeypatch, tmp_path):
    from .benchmark import evaluate, _write_pair
    use_transport(monkeypatch, lambda req: httpx.Response(402, json={'error': {'message': 'payment'}}))
    _write_pair(tmp_path/'a.docx', *next(samples(12, 1)))
    dest = tmp_path/'results'
    with pytest.raises(RuntimeError, match='402'):
        evaluate(tmp_path, dest, use_model=True)
    assert len((dest/'evidence.jsonl').read_text(encoding='utf8').splitlines()) == 1
    assert not (dest/'summary.json').exists()



def test_apizn_uses_separate_provider(official, monkeypatch):
    key_file = agent.os.environ['COURSE_DEEPSEEK_KEY_FILE']
    monkeypatch.setenv('COURSE_APIZN_KEY_FILE', key_file)
    with pytest.raises(ValueError, match='一个站点'):
        agent.Adviser()
    monkeypatch.delenv('COURSE_DEEPSEEK_KEY_FILE')
    monkeypatch.setenv('COURSE_MODEL', 'deepseek-v4.1-flash')
    info = official.get('/api/config').json()
    assert info['provider'] == 'APIZN' and info['prefer_online']
    assert key_file not in json.dumps(info)
    adviser = agent.Adviser()
    assert adviser.client.openai_api_base == 'https://ai.apizn.com/v1'
    assert adviser.client.extra_body == {'thinking': {'type': 'disabled'}}


def test_saved_online_decisions_resume_without_key_or_connection(official, monkeypatch):
    def response(request):
        call = dict(id='reply', type='function', function=dict(
            name='Rules', arguments=json.dumps({'body': {'size': 12}})))
        return httpx.Response(200,json=dict(id='answer',object='chat.completion',created=1,
            model='deepseek-flash',choices=[dict(index=0,finish_reason='tool_calls',
            message=dict(role='assistant',content='',tool_calls=[call]))],
            usage=dict(prompt_tokens=20,completion_tokens=10,total_tokens=30)))
    use_transport(monkeypatch, response)
    from io import BytesIO
    from docx import Document
    from docx.shared import Pt
    doc = Document()
    doc.add_paragraph('确定为普通正文的句子。').runs[0].font.size=Pt(9)
    data=BytesIO()
    doc.save(data)
    r=official.post('/api/review',files={'file':('a.docx',data.getvalue())},
                    data={'use_model':True,'instruction':'正文小四','mode':'preapprove'}).json()
    a=r['audit']
    assert a['ok'] and a['calls']==1 and a['approval_count']==1
    monkeypatch.delenv('COURSE_DEEPSEEK_KEY_FILE')
    monkeypatch.delenv('COURSE_MODEL')
    monkeypatch.setattr(agent,'ChatOpenAI',lambda **kw: pytest.fail('续审不得初始化模型客户端'))
    res=official.post('/api/review',data={'parent_id':a['version_id'],
                    'decisions':json.dumps({a['operations'][0]['id']:'approve'})})
    assert res.status_code==200
    result=res.json()['audit']
    assert result['ok'] and result['calls']==0 and result['reused']
    assert result['model']==a['model'] and result['provider']==a['provider']
