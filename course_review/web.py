import base64
import json
import os
import re
from hashlib import sha256
from pathlib import Path

from fastapi import Body, FastAPI, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .workflow import DEFAULT_INSTRUCTION, review
from .operations import MODES
from . import versions

STATIC = Path(__file__).with_name('static')
MAX_SIZE = 20 * 1024**2
app = FastAPI(title='课程设计报告格式审查与修复系统')
app.mount('/static', StaticFiles(directory=STATIC))


@app.get('/')
def home():
    return FileResponse(STATIC / 'index.html')


@app.get('/api/config')
def config():
    model = os.getenv('COURSE_MODEL', '').strip()
    official = bool(os.getenv('COURSE_DEEPSEEK_KEY_FILE'))
    provider = 'DeepSeek' if official else 'APIZN' if os.getenv('COURSE_APIZN_KEY_FILE') else ''
    return {
        'configured': bool(model),
        'model': model,
        'provider': provider,
        'prefer_online': bool(model and provider) and os.getenv('COURSE_PREFER_ONLINE') == '1',
        'instruction': DEFAULT_INSTRUCTION,
    }


@app.get('/api/demo')
def sample():
    from .benchmark import demo

    return Response(demo(), media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                    headers={'Content-Disposition': 'attachment; filename="demo.docx"'})


def read_docx(file: UploadFile, label: str) -> bytes:
    if not (file.filename or '').lower().endswith('.docx'):
        raise HTTPException(422, f'{label}应为 .docx 文件。')
    data = file.file.read(MAX_SIZE + 1)
    if len(data) > MAX_SIZE:
        raise HTTPException(413, f'{label}大小超过 20 MiB。')
    if not data:
        raise HTTPException(422, f'{label}为空，请重新选择。')
    return data


def parse_choices(raw: str) -> dict:
    try:
        choices = json.loads(raw)
    except (ValueError, RecursionError):
        raise HTTPException(422, '复核记录解析失败，请重置段落选择。') from None
    if not isinstance(choices, dict) or any(not key.strip() for key in choices):
        raise HTTPException(422, '请按段落编号提交复核记录。')
    return choices


def _version_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except KeyError:
        raise HTTPException(404, '指定版本不存在') from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


def _encode(data):
    return base64.b64encode(data).decode('ascii') if data else None


@app.get('/api/versions')
def history(document_id: str | None = None):
    return {'versions': _version_call(versions.history, document_id)}


@app.get('/api/versions/{version_id}/source')
def source(version_id: str):
    stored = _version_call(versions.load, version_id)
    return dict(file=_encode(stored['original']), template=_encode(stored['template']))


@app.get('/api/versions/{version_id}')
def version(version_id: str):
    stored = _version_call(versions.load, version_id)
    audit = stored['audit']
    return dict(audit=audit, docx=_encode(stored['output']), filename=stored['filename'],
                instruction=stored['instruction'], use_model=stored['use_model'],
                has_template=stored['template'] is not None,
                failures=_version_call(versions.failures, audit['document_id']))


@app.post('/api/versions/{version_id}/restore')
def restore(version_id: str, parent_id: str = Body(embed=True)):
    restored = _version_call(versions.restore, version_id, parent_id)
    return version(restored['version_id'])


@app.post('/api/review')
def run_review(file: UploadFile | None = None, instruction: str | None = Form(None),
               use_model: bool | None = Form(None), overrides: str | None = Form(None),
               template: UploadFile | None = None, resume_id: str = Form(''),
               numbers: str | None = Form(None), decisions: str | None = Form(None),
               edits: str | None = Form(None), parent_id: str | None = Form(None),
               mode: str | None = Form(None), request_id: str | None = Form(None)):
    stored = _version_call(versions.load, parent_id) if parent_id else None
    previous = stored['audit'] if stored else {}
    if mode is not None and mode not in MODES:
        raise HTTPException(422, '请选择支持的审批模式')
    if not stored and file is None:
        raise HTTPException(422, '请上传报告原件')
    data = read_docx(file, '报告') if file else stored['original']
    filename = stored['filename'] if stored else Path(file.filename).name
    raw_template = read_docx(template, '模板') if template else None
    if stored:
        if template is None:
            raw_template = stored['template']
        if instruction is None:
            instruction = stored['instruction']
        if use_model is None:
            use_model = stored['use_model']
        if (data, raw_template, instruction.strip(), use_model) != (
                stored['original'], stored['template'], stored['instruction'], stored['use_model']):
            raise HTTPException(409, '原件或规范已改变，请作为新的任务审查')
        saved_resume = previous.get('resume_id')
        if not saved_resume or (resume_id and resume_id != saved_resume):
            raise HTTPException(409, '复核标识与父版本不匹配')
        resume_id = saved_resume
        mode = mode or previous['mode']
    instruction = (instruction or '').strip()
    use_model = bool(use_model)
    if not instruction and raw_template is None:
        raise HTTPException(422, '请上传 Word 模板或填写格式规范。')
    if use_model and not stored and not config()['configured']:
        raise HTTPException(422, '请先配置 COURSE_MODEL 或使用离线模式。')

    def selections(raw, name):
        return parse_choices(raw) if raw is not None else previous.get(name, {})

    choices = selections(overrides, 'overrides')
    numbering = selections(numbers, 'numbers')
    approvals = selections(decisions, 'decisions')
    attributes = selections(edits, 'edits')
    if any(type(role) is not int or role not in range(-1, 4) for role in choices.values()):
        raise HTTPException(422, '复核记录必须使用段落编号和 -1 至 3 的整数角色。')
    for value in numbering.values():
        if not isinstance(value, str) or (value and not re.fullmatch(r'[1-9][0-9]{0,2}(?:[.][1-9][0-9]{0,2}){0,2}', value)):
            raise HTTPException(422, '请填写一至三级数字编号，例如 1.1.2，或选择保留原编号。')
    options = {'overrides': choices} if choices else {}
    if stored and use_model:
        options['saved_model'] = (previous['provider'], previous['model'])
    if raw_template is not None:
        options['template'] = raw_template
    if mode:
        options['mode'] = mode
    if approvals:
        options['decisions'] = approvals
    if attributes:
        options['edits'] = attributes
    if resume_id.strip():
        options['resume_id'] = resume_id.strip()
    if numbering:
        options['numbers'] = numbering
    if request_id:
        # Bind a retry to the submitted inputs, never to elapsed time or model output.
        params = [parent_id, filename, sha256(data).hexdigest(), instruction, use_model,
                  sha256(raw_template).hexdigest() if raw_template is not None else None,
                  mode or 'hybrid', resume_id, choices, numbering, approvals, attributes]
        digest = sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
        cached = _version_call(versions.find_request, request_id)
        if cached:
            if cached['audit'].get('request_digest') != digest:
                raise HTTPException(409, '此请求已处理，输入已改变，请重新提交。')
            return {'audit': cached['audit'], 'docx': _encode(cached['output'])}
    audit, output = review(data, instruction, use_model=use_model, interactive=True, **options)
    if request_id:
        audit['request_digest'] = digest
    if not audit['ok'] or not output:
        _version_call(versions.record_failure, parent_id, audit)
        return {'audit': audit, 'docx': None}
    audit = _version_call(versions.save, data, raw_template, instruction, use_model, filename,
                          audit, output, parent_id, review_request_id=request_id)
    return {'audit': audit, 'docx': _encode(output)}
