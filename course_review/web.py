import base64
import json
import os
import re
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import Lock

from fastapi import Body, Depends, FastAPI, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .agent import Adviser, valid_model_id
from .workflow import DEFAULT_INSTRUCTION, review
from .operations import MODES
from . import sites, versions
from .visual import router as visual_router

STATIC = Path(__file__).with_name('static')
MAX_SIZE = 20 * 1024**2
app = FastAPI(title='课程设计报告格式审查与修复系统')
app.include_router(visual_router)
app.mount('/static', StaticFiles(directory=STATIC))

_running = set()
_guard = Lock()


@contextmanager
def exclusive(data, stored=None, request_id=None):
    """Serialize conflicting work within this local server; allow unrelated uploads."""
    keys = {sha256(data).hexdigest()}
    if request_id:
        keys.add(('request', request_id))
    if stored:
        audit = stored['audit']
        keys.update([audit['document_id'],audit['output_sha256'],audit['input_sha256']])
    with _guard:
        if _running.intersection(keys):
            raise HTTPException(409, '此文档正在审查或保存，请等待本次操作完成。')
        _running.update(keys)
    try:
        yield
    finally:
        with _guard:
            _running.difference_update(keys)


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


def _check_model(model_id, provider, site_id=None):
    if os.getenv('COURSE_OFFLINE') == '1':
        raise HTTPException(403, '本次服务仅使用本机规则。')
    if model_id is not None and not valid_model_id(model_id):
        raise HTTPException(422, '模型名称无效，请从列表选择或填写模型 ID。')
    site = None
    if site_id and site_id != 'default':
        site = sites.connection(site_id)
        expected = site.name
    else:
        settings = config()
        if not settings['configured']:
            raise HTTPException(422, '请在模型设置中添加站点或使用本机规则。')
        expected = settings['provider'] or 'OpenAI 兼容接口'
    if provider and provider != expected:
        raise HTTPException(409, '服务端模型站点已变更，请刷新页面后重新确认。')
    return site


def _local_settings(request: Request):
    origin = request.headers.get('origin')
    if origin and origin != str(request.base_url).rstrip('/'):
        raise HTTPException(403, '请从当前工作台配置模型站点。')
    if os.getenv('COURSE_OFFLINE') == '1':
        raise HTTPException(403, '服务以 --offline 启动，本次仅使用本机规则。')


@app.get('/api/sites')
def site_catalog():
    return sites.catalog(config())


async def _site_form(request: Request):
    _local_settings(request)
    async with request.form(max_files=1, max_fields=16, max_part_size=16384) as supplied:
        values = dict(supplied)
        upload = values.pop('key_file', None)
        if any(not isinstance(v, str) for v in values.values()):
            raise HTTPException(422, '请检查站点配置。')
        key = values.pop('api_key', '').strip()
        if upload:
            if key or isinstance(upload, str) or not (upload.filename or '').lower().endswith('.txt'):
                raise HTTPException(422, '请填写 API Key 或选择一个 .txt 密钥文件。')
            data = await upload.read(16385)
            try:
                key = data.decode('utf-8-sig').strip()
            except UnicodeError:
                raise HTTPException(422, '密钥文件应为 UTF-8 编码。') from None
            if len(data) > 16384 or not key:
                raise HTTPException(422, '请上传包含一个密钥的 .txt 文件，最大 16 KiB。')
    return values, key


def _model_target(request: Request, form=Depends(_site_form)):
    values, key = form
    site_id = values.get('site_id') or 'default'
    listing = request.url.path == '/api/models'
    model_id = values.get('model_id') or None
    if site_id == 'new' or key or values.keys() & {'base_url', 'name', 'clear_key'}:
        site = sites.connection(site_id, fields=values, key=key,
                                clear=values.get('clear_key') == 'true', listing=listing)
        return site.model or 'model-list', site
    return model_id, _check_model(model_id, values.get('provider'), site_id)


@app.post('/api/sites')
def save_site(form=Depends(_site_form)):
    values, key = form
    site = sites.connection(values.get('site_id') or 'new', fields=values, key=key,
                            clear=values.get('clear_key') == 'true')
    return {'site': sites.save(site)}


@app.delete('/api/sites/{site_id}')
def delete_site(site_id: str, request: Request):
    _local_settings(request)
    sites.delete(site_id)
    return {'ok': True}


@app.get('/api/models')
@app.post('/api/models')
def model_options(target=Depends(_model_target)):
    model_id, site = target
    adviser = None
    try:
        adviser = Adviser(model_id, site=site)
        client = adviser.client.root_client.with_options(timeout=min(15, site.timeout) if site else 15)
        models = sorted({item.id for item in client.models.list() if valid_model_id(item.id)})
    except Exception as exc:
        status = getattr(exc, 'status_code', None)
        message = f'站点返回 HTTP {status}。' if isinstance(status, int) else ''
        raise HTTPException(502, message + '无法获取模型列表，请检查服务配置或手动填写模型名称。') from None
    finally:
        if site and adviser:
            adviser.close()
    return {'models': models}


@app.post('/api/model-test')
def test_model(target=Depends(_model_target)):
    model_id, site = target
    adviser = None
    try:
        adviser = Adviser(model_id, site=site)
        adviser.rules('正文小四宋体')
        # rules() may use the deterministic parser. The probe must check the model's own output.
        ok = adviser.proposed_rules == {'0': {'font': '宋体', 'size': 12}}
        message = '结构化调用通过，正确识别宋体、12 磅。' if ok else '服务已响应，模型返回的格式要求与测试样例不符。'
    except ValueError as exc:
        ok = False
        message = str(exc) if adviser and adviser.calls else '模型初始化失败，请检查密钥文件及服务配置。'
    except Exception:
        ok = False
        message = '模型测试失败，请检查模型名称和结构化调用配置。'
    finally:
        if site and adviser:
            adviser.close()
    return dict(ok=ok, message=message, calls=adviser.calls if adviser else 0,
                tokens=adviser.tokens if adviser else 0)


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


def _cached(request_id, digest):
    if request_id:
        cached = _version_call(versions.find_request, request_id)
        if cached:
            if cached['audit'].get('request_digest') != digest:
                raise HTTPException(409, '此请求已处理，输入已改变，请重新提交。')
            return {'audit': cached['audit'], 'docx': _encode(cached['output'])}
    return None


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
    parent = _version_call(versions.load, parent_id)
    with exclusive(parent['output'], parent):
        restored = _version_call(versions.restore, version_id, parent_id)
        return version(restored['version_id'])


def _snapshot(file, version_id, digest):
    if bool(file) == bool(version_id):
        raise HTTPException(422, '请指定一份上传文件或已保存版本。')
    stored = _version_call(versions.load, version_id) if version_id else None
    data = stored['output'] if stored else read_docx(file, '报告')
    if digest and digest != sha256(data).hexdigest():
        raise HTTPException(409, '文档摘要已变化，请重新载入后继续。')
    return data, stored


@app.post('/api/inspect')
def inspect_report(instruction: str = Form(), scope: str = Form('{}'), use_model: bool = Form(False),
                   file: UploadFile | None = None, version_id: str | None = Form(None),
                   template: UploadFile | None = None, digest: str = Form(''),
                   model_id: str | None = Form(None), provider: str | None = Form(None),
                   site_id: str | None = Form(None)):
    site = _check_model(model_id, provider, site_id) if use_model else None
    data, stored = _snapshot(file, version_id, digest)
    with exclusive(data, stored):
        from .inspection import inspect_document
        from .package import check_package
        request_scope = parse_choices(scope) or {'type':'all'}
        raw_template = read_docx(template, '模板') if template else None
        if not instruction.strip():
            raise HTTPException(422, '请填写审查要求。')
        try:
            check_package(data, validate=False)
            result = inspect_document(data, instruction.strip(), raw_template, use_model, request_scope,
                                      model_id=model_id, site=site)
        except ValueError as exc:
            raise HTTPException(422, str(exc)[:400]) from None
        return dict(result, input_sha256=sha256(data).hexdigest(), version_id=version_id)


@app.post('/api/manual')
def manual(changes: str = Form(), digest: str = Form(), file: UploadFile | None = None,
           parent_id: str | None = Form(None), request_id: str | None = Form(None)):
    data, stored = _snapshot(file, parent_id, digest)
    if digest != sha256(data).hexdigest():
        raise HTTPException(409, '请重新载入保存版本并核对文档摘要。')
    with exclusive(data, stored, request_id):
        try:
            edits = json.loads(changes)
        except (ValueError, RecursionError):
            raise HTTPException(422, '无法读取手动格式调整。') from None
        if not isinstance(edits, list) or not edits or not all(isinstance(item, dict) for item in edits):
            raise HTTPException(422, '请先选择要修改的属性。')
        filename = stored['filename'] if stored else Path(file.filename).name
        try:
            identity = json.dumps(['manual', parent_id, digest, filename, edits], sort_keys=True, allow_nan=False)
        except (ValueError, RecursionError):
            raise HTTPException(422, '修改参数无法保存，请检查格式值。') from None
        request_digest = sha256(identity.encode()).hexdigest()
        if cached := _cached(request_id, request_digest):
            return cached
        from .manual import apply_manual
        try:
            audit, output = apply_manual(data, edits)
        except ValueError as exc:
            raise HTTPException(422, str(exc)[:400]) from None
        if not output or not audit['ok']:
            _version_call(versions.record_failure, parent_id, audit)
            raise HTTPException(422, '；'.join(audit.get('errors', [])) or '手动修改校验失败。')
        if audit.get('input_sha256') != digest:
            raise HTTPException(409, '手动修改所用的输入快照与提交摘要不一致。')
        source = stored['original'] if stored else data
        template = stored['template'] if stored else None
        audit.update(mode='manual', model_mode='手动', manual_base_sha256=digest,
                     request_digest=request_digest,
                     input_sha256=sha256(source).hexdigest(), resume_id=None,
                     template_sha256=sha256(template).hexdigest() if template else None,
                     execution_compliance='已核验手动修改',template_compliance='需重新审查' if template else '未提供模板')
        audit = _version_call(versions.save, source, template, stored['instruction'] if stored else DEFAULT_INSTRUCTION,
                              stored['use_model'] if stored else False, filename, audit, output, parent_id,
                              review_request_id=request_id)
        return {'audit':audit,'docx':_encode(output)}


@app.post('/api/review')
def run_review(file: UploadFile | None = None, instruction: str | None = Form(None),
               use_model: bool | None = Form(None), overrides: str | None = Form(None),
               template: UploadFile | None = None, resume_id: str = Form(''),
               numbers: str | None = Form(None), decisions: str | None = Form(None),
               edits: str | None = Form(None), parent_id: str | None = Form(None),
               mode: str | None = Form(None), request_id: str | None = Form(None),
               model_id: str | None = Form(None), provider: str | None = Form(None),
               site_id: str | None = Form(None)):
    stored = _version_call(versions.load, parent_id) if parent_id else None
    previous = stored['audit'] if stored else {}
    if mode is not None and mode not in MODES:
        raise HTTPException(422, '请选择支持的审批模式')
    if not stored and file is None:
        raise HTTPException(422, '请上传报告原件')
    from_manual = previous.get('mode') == 'manual'
    if from_manual and resume_id:
        raise HTTPException(409, '手动稿需要重新审查，请清除旧复核标识。')
    data = read_docx(file, '报告') if file else stored['output' if from_manual else 'original']
    filename = stored['filename'] if stored else Path(file.filename).name
    raw_template = read_docx(template, '模板') if template else None
    if stored:
        # Re-uploading the saved manual output expresses a fresh UI choice of
        # template, including an empty one. A parent-only call inherits defaults.
        if template is None and not (from_manual and file is not None):
            raw_template = stored['template']
        if instruction is None:
            instruction = stored['instruction']
        if use_model is None:
            use_model = stored['use_model']
        if from_manual:
            if data != stored['output']:
                raise HTTPException(409, '上传的文件与当前手动稿不一致，请重新载入。')
            # A manual output is a new immutable input. Its earlier graph decisions
            # and any checkpoint attached to an older restore do not apply to it.
            previous = {}
        else:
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
    site = _check_model(model_id, provider, site_id) if use_model and not previous else None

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
    if previous and use_model:
        if (model_id and model_id != previous['model']) or (provider and provider != previous['provider']):
            raise HTTPException(409, '模型与已保存分析不一致，请使用原模型续审或发起新的审查。')
        options['saved_model'] = (previous['provider'], previous['model'])
        saved_site = previous.get('model_site')
        if site_id and site_id != (saved_site['id'] if saved_site else 'default'):
            raise HTTPException(409, '此站点与原审查不一致，请新建审查。')
        if saved_site:
            options['saved_model'] += (saved_site['id'],)
    elif use_model:
        if site:
            options['site'] = site
        if model_id:
            options['model_id'] = model_id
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
    with exclusive(data, stored, request_id):
        # Bind a retry to the submitted inputs, never to elapsed time or model output.
        params = [parent_id, filename, sha256(data).hexdigest(), instruction, use_model,
                  sha256(raw_template).hexdigest() if raw_template is not None else None,
                  mode or 'hybrid', resume_id, choices, numbering, approvals, attributes]
        if site:
            params.append([site.id, model_id or site.model])
        elif use_model and not previous and model_id:
            params.append([config()['provider'], model_id])
        digest = sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
        if cached := _cached(request_id, digest):
            return cached
        audit, output = review(data, instruction, use_model=use_model, interactive=True, **options)
        if previous.get('model_site'):
            audit['model_site'] = previous['model_site']
        if request_id:
            audit['request_digest'] = digest
        if from_manual:
            audit['source_version_id'] = parent_id
        if not audit['ok'] or not output:
            _version_call(versions.record_failure, parent_id, audit)
            return {'audit': audit, 'docx': None}
        audit = _version_call(versions.save, data, raw_template, instruction, use_model, filename,
                              audit, output, None if from_manual else parent_id, review_request_id=request_id)
        return {'audit': audit, 'docx': _encode(output)}
