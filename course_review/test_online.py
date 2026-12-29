"""HTTP contract tests with synthetic data. No real key or external service."""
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
