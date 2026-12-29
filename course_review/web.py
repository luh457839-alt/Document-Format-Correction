import base64
import json
import os
import re
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .workflow import DEFAULT_INSTRUCTION, review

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


@app.post('/api/review')
def run_review(file: UploadFile, instruction: str = Form(''), use_model: bool = Form(False),
               overrides: str = Form('{}'), template: UploadFile | None = None,
               resume_id: str = Form(''), numbers: str = Form('{}')):
    instruction = instruction.strip()
    if not instruction and template is None:
        raise HTTPException(422, '请上传 Word 模板或填写格式规范。')
    if use_model and not config()['configured']:
        raise HTTPException(422, '请先配置 COURSE_MODEL 或使用离线模式。')
    choices = parse_choices(overrides)
    numbering = parse_choices(numbers)
    if any(type(role) is not int or role not in range(-1, 4) for role in choices.values()):
        raise HTTPException(422, '复核记录必须使用段落编号和 -1 至 3 的整数角色。')
    for value in numbering.values():
        if not isinstance(value, str) or (value and not re.fullmatch(r'[1-9][0-9]{0,2}(?:[.][1-9][0-9]{0,2}){0,2}', value)):
            raise HTTPException(422, '请填写一至三级数字编号，例如 1.1.2，或选择保留原编号。')
    data = read_docx(file, '报告')
    options = {'overrides': choices} if choices else {}
    if template is not None:
        options['template'] = read_docx(template, '模板')
    if resume_id.strip():
        options['resume_id'] = resume_id.strip()
    if numbering:
        options['numbers'] = numbering
    audit, output = review(data, instruction, use_model=use_model, interactive=True, **options)
    encoded = base64.b64encode(output).decode('ascii') if audit['ok'] and output else None
    return {'audit': audit, 'docx': encoded}
