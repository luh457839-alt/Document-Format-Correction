"""Read-only projections of saved versions. Native conversion is optional and explicit."""
from collections import OrderedDict
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Lock

from fastapi import APIRouter, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from starlette.responses import JSONResponse

from . import versions
from .package import check_package

router = APIRouter()
SAMPLE = Path(__file__).with_name('experiments') / 'v2-template'
DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
PRIVATE = {'Cache-Control': 'private, no-store'}


def _load(version_id):
    try:
        return versions.load(version_id)
    except KeyError:
        raise HTTPException(404, '版本不存在，请重新选择。') from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


def _pair(version_id, base):
    current = _load(version_id)
    before = _load(base or current['audit']['original_version_id'])
    if current['audit']['document_id'] != before['audit']['document_id']:
        raise HTTPException(409, '请选择同一份报告的版本。')
    return before, current


def _metadata(record):
    audit = record['audit']
    return dict(id=audit['version_id'], version=audit['version'], sha256=audit['output_sha256'])


def _compare(before, after):
    from .comparison import compare
    try:
        return compare(before, after)
    except Exception as exc:
        raise HTTPException(422, '无法解析文档对照，请检查文件或切换至分页预览。') from exc


@router.get('/api/example/source')
def sample_source():
    return FileResponse(SAMPLE/'模拟报告原件.docx', media_type=DOCX, filename='校园能源监测.docx')


@router.get('/api/example')
def example():
    before = (SAMPLE/'模拟报告原件.docx').read_bytes()
    after = (SAMPLE/'人工确认修复稿.docx').read_bytes()
    return dict(before=dict(sha256=sha256(before).hexdigest()), after=dict(sha256=sha256(after).hexdigest()),
                rows=_compare(before,after))


@router.post('/api/preview')
def preview(file: UploadFile):
    from .web import read_docx
    data = read_docx(file, '报告')
    try:
        check_package(data, validate=False)
    except Exception as exc:
        raise HTTPException(422, '请检查 DOCX 格式，文档结构无法读取。') from exc
    return JSONResponse(dict(rows=_compare(data,data), sha256=sha256(data).hexdigest()), headers=PRIVATE)


@router.get('/api/versions/{version_id}/compare')
def compare_versions(version_id: str, base: str | None = None):
    before, current = _pair(version_id, base)
    try:
        versions_for_doc = versions.history(current['audit']['document_id'])
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return JSONResponse(dict(before=_metadata(before), after=_metadata(current),
                             versions=versions_for_doc, rows=_compare(before['output'],current['output'])),
                        headers=PRIVATE)


@router.get('/api/native')
def capabilities():
    from .native import capabilities as available
    return available()


# Serialize access to the Word desktop worker and the non-thread-safe PDFium library.
_native_lock = Lock()
_pdf_lock = Lock()
_pdfs = OrderedDict()
_CACHE_LIMIT = 64 * 1024 * 1024


def _pdf(record):
    from .native import pdf
    if not capabilities()['pdf']:
        raise HTTPException(503, '此设备未启用分页预览，可继续查看段落对比。')
    digest = record['audit']['output_sha256']
    with _native_lock:
        if digest in _pdfs:
            _pdfs.move_to_end(digest)
            return _pdfs[digest]
        try:
            data = pdf(record['output'])
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(422, str(exc)) from None
        if len(data) <= _CACHE_LIMIT:
            _pdfs[digest] = data
            while sum(map(len,_pdfs.values())) > _CACHE_LIMIT:
                _pdfs.popitem(last=False)
        return data


@router.get('/api/versions/{version_id}/pages')
def pages(version_id: str, page: int | None = None):
    data = _pdf(_load(version_id))
    import pypdfium2 as pdfium
    with _pdf_lock, pdfium.PdfDocument(data) as document:
        if page is None:
            return JSONResponse(dict(count=len(document),engine=capabilities()['engine']),headers=PRIVATE)
        if not 1 <= page <= len(document):
            raise HTTPException(404, '页码超出文档范围。')
        current = document[page-1]
        try:
            scale = min(2, 1900 / max(current.get_size()))
            bitmap = current.render(scale=scale)
            try:
                stream = BytesIO()
                bitmap.to_pil().save(stream, 'PNG')
                return Response(stream.getvalue(), media_type='image/png', headers=PRIVATE)
            finally:
                bitmap.close()
        finally:
            current.close()


@router.get('/api/versions/{version_id}/revisions')
def revisions(version_id: str, base: str | None = None):
    from .native import compare
    before, current = _pair(version_id, base)
    if before['output'] == current['output']:
        raise HTTPException(409, '这两个版本内容相同。')
    if not capabilities()['word']:
        raise HTTPException(503, '生成修订副本需要本机 Microsoft Word。')
    with _native_lock:
        try:
            result = compare(before['output'],current['output'])
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(422, str(exc)) from None
    filename = 'review-V{}-V{}.docx'.format(before['audit']['version'],current['audit']['version'])
    return Response(result,media_type=DOCX,
                    headers={**PRIVATE, 'Content-Disposition': f'attachment; filename="{filename}"'})
