import base64
import os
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
    return {'configured': bool(os.getenv('COURSE_MODEL', '').strip()), 'instruction': DEFAULT_INSTRUCTION}


@app.get('/api/demo')
def sample():
    from .benchmark import demo

    return Response(demo(), media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                    headers={'Content-Disposition': 'attachment; filename="demo.docx"'})


@app.post('/api/review')
def run_review(file: UploadFile, instruction: str = Form(), use_model: bool = Form(False)):
    instruction = instruction.strip()
    if not (file.filename or '').lower().endswith('.docx') or not instruction:
        raise HTTPException(422, '请选择 .docx 文件并填写格式规范。')
    if use_model and not config()['configured']:
        raise HTTPException(422, '请先配置 COURSE_MODEL 或使用离线模式。')
    data = file.file.read(MAX_SIZE + 1)
    if len(data) > MAX_SIZE:
        raise HTTPException(413, '报告大小超过 20 MiB。')
    if not data:
        raise HTTPException(422, '文件为空，请重新选择报告。')
    audit, output = review(data, instruction, use_model=use_model)
    encoded = base64.b64encode(output).decode('ascii') if audit['ok'] and output else None
    return {'audit': audit, 'docx': encoded}
