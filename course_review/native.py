"""Optional local Word bridge. Only the bounded worker process opens desktop Word."""

from contextlib import contextmanager
import importlib.util
from io import BytesIO
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from uuid import uuid4
from zipfile import ZipFile

from lxml import etree

from .package import W, check_package


_WORD_SLOT = BoundedSemaphore(1)
_TIMEOUT = 90
_MAX_BYTES = 20 * 1024 * 1024
_CHANGES = {'ins', 'del', 'moveFrom', 'moveTo', 'pPrChange', 'rPrChange', 'sectPrChange',
            'tblPrChange', 'tblGridChange', 'trPrChange', 'tcPrChange', 'numberingChange',
            'cellIns', 'cellDel', 'cellMerge'}
_UNSUPPORTED = {'object', 'control', 'altChunk', 'subDoc', 'mailMerge', 'attachedTemplate',
                'dataSource', 'OLEObject', 'oleObj', 'externalData'}
_SAFE_FIELDS = {'PAGE', 'NUMPAGES', 'SECTION', 'SECTIONPAGES', 'SEQ', 'REF', 'PAGEREF',
                'STYLEREF', 'TOC', 'NOTEREF', 'TC', 'XE'}


def capabilities() -> dict:
    """Probe registration without launching Word or attaching to an existing instance."""
    word = False
    if sys.platform == 'win32' and importlib.util.find_spec('win32com'):
        import winreg
        try:
            clsid = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, r'Word.Application\CLSID')
            command = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, 'CLSID\\' + clsid + r'\LocalServer32')
            word = 'winword.exe' in command.lower()
        except OSError:
            pass
    return dict(word=word, pdf=word, engine='Word' if word else '')


def _check_field(code):
    name = code.strip().split(maxsplit=1)
    if not name or name[0].upper() not in _SAFE_FIELDS:
        raise ValueError('文档包含不支持的动态域，请在副本中解除域后重试')


def _inspect(data, *, result=False):
    """Reject linked, active or pre-revised inputs before starting a desktop process."""
    if not isinstance(data, bytes) or not data or len(data) > _MAX_BYTES:
        raise ValueError('需要不超过 20 MiB 的 DOCX 文件')
    check_package(data)
    changes = 0
    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True)
    with ZipFile(BytesIO(data)) as package:
        for part in package.namelist():
            path = part.lower()
            if path.startswith(('word/embeddings/', 'word/activex/', 'customui/', '_xmlsignatures/')):
                raise ValueError('文档包含嵌入对象、活动内容或签名，无法生成本地对照')
            if path.endswith('.rels'):
                for rel in etree.fromstring(package.read(part), parser):
                    if rel.get('TargetMode') == 'External':
                        raise ValueError('文档有外部链接，请先在副本中移除外部关系')
                continue
            if not path.endswith(('.xml', '.vml')):
                continue
            root = etree.fromstring(package.read(part), parser)
            if root.getroottree().docinfo.doctype:
                raise ValueError('不支持带 DTD 的部件')
            fields = []
            for node in root.iter():
                if not isinstance(node.tag, str):
                    continue
                name = etree.QName(node).localname
                if name == 'documentProtection' and node.get(W + 'enforcement') in ('1', 'true', 'on'):
                    raise ValueError('文档已启用编辑保护，请改用可编辑副本')
                if name in _UNSUPPORTED or (name == 'updateFields' and node.get(W + 'val') not in ('0', 'false', 'off')):
                    raise ValueError('文档包含自动更新、外部模板或活动对象，请使用静态副本')
                if name in ('imagedata', 'fill', 'image', 'img') and any(
                        etree.QName(attr).localname in ('src', 'href') for attr in node.attrib):
                    raise ValueError('文档包含外部图形地址，请改为内嵌图片')
                if not node.tag.startswith(W):
                    continue
                if name in _CHANGES:
                    changes += 1
                elif name == 'fldSimple':
                    _check_field(node.get(W + 'instr', ''))
                elif name == 'fldChar':
                    mode = node.get(W + 'fldCharType')
                    if mode == 'begin':
                        fields.append([])
                    elif mode == 'end':
                        if not fields:
                            raise ValueError('域结构不完整，请检查原件')
                        _check_field(''.join(fields.pop()))
                elif name in ('instrText', 'delInstrText'):
                    if not fields:
                        raise ValueError('无法确认域指令，请检查原件')
                    fields[-1].append(node.text or '')
            if fields:
                raise ValueError('域结构不完整，请检查原件')
    if changes and not result:
        raise ValueError('文档已有修订，请先在副本中接受或拒绝已有修订')
    if result and not changes:
        raise ValueError('Word 未生成可识别的修订，请使用页面对照')


def _own_instance(app, existing):
    """Bind only this newly created hidden Word process to the worker lifetime."""
    import win32api
    import win32con
    import win32gui
    import win32job
    import win32process

    marker = 'CourseReview-' + uuid4().hex
    app.Caption = marker
    hwnd = win32gui.FindWindow('OpusApp', marker)
    if not hwnd:
        raise RuntimeError('无法定位独立的 Word 进程')
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    if pid in existing:
        raise RuntimeError('Word 进程已在运行，无法隔离')
    job = win32job.CreateJobObject(None, marker)
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    info['BasicLimitInformation']['LimitFlags'] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    rights = win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE | win32con.SYNCHRONIZE
    process = win32api.OpenProcess(rights, False, pid)
    win32job.AssignProcessToJobObject(job, process)
    return job, process


@contextmanager
def _word():
    import win32event
    import win32process
    from win32com.client import DispatchEx

    existing = set(win32process.EnumProcesses())
    app = DispatchEx('Word.Application')
    if app.Visible or app.Documents.Count:
        raise RuntimeError('未获得空白隐藏的独立 Word 实例')
    job = None
    try:
        app.AutomationSecurity = 3  # msoAutomationSecurityForceDisable
        app.DisplayAlerts = 0
        job, process = _own_instance(app, existing)
        yield app
    finally:
        try:
            app.Quit(SaveChanges=0)
        finally:
            del app
            if job is not None:
                # Quit can return before the document handles have been released.
                win32event.WaitForSingleObject(process, 3000)
                job.Close()
                win32event.WaitForSingleObject(process, 3000)
                process.Close()


def _open(app, path):
    return app.Documents.Open(str(path), ConfirmConversions=False, ReadOnly=True,
                              AddToRecentFiles=False, Visible=False, OpenAndRepair=False,
                              NoEncodingDialog=True, PasswordDocument=uuid4().hex[:12])


def _worker(mode):
    folder = Path.cwd()
    with _word() as app:
        source = _open(app, folder / 'before.docx')
        if mode == 'pdf':
            source.Repaginate()
            source.ExportAsFixedFormat(str(folder / 'pages.pdf'), 17, OpenAfterExport=False,
                                       IncludeDocProps=False, Item=0)
        else:
            target = _open(app, folder / 'after.docx')
            compared = app.CompareDocuments(source, target, Destination=2, Granularity=0,
                                            CompareFormatting=True, CompareCaseChanges=True,
                                            CompareWhitespace=True, CompareTables=True,
                                            CompareHeaders=True, CompareFootnotes=True,
                                            CompareTextboxes=True, CompareFields=True,
                                            CompareComments=True, CompareMoves=True,
                                            RevisedAuthor='课程设计报告审查', IgnoreAllComparisonWarnings=True)
            if not compared.Revisions.Count:
                return 3
            compared.SaveAs2(str(folder / 'changes.docx'), FileFormat=12, AddToRecentFiles=False)
            compared.Close(SaveChanges=0)
            target.Close(SaveChanges=0)
            del compared, target
        source.Close(SaveChanges=0)
        del source, app
    return 0


def _run(mode, before, after=None):
    if not capabilities()['word']:
        raise RuntimeError('本机未检测到 Word 桌面版及 pywin32，请使用页面对照')
    if not _WORD_SLOT.acquire(timeout=10):
        raise RuntimeError('本机 Word 正在生成其他文档，请稍后重试')
    try:
        with TemporaryDirectory(prefix='course-word-') as tmp:
            folder = Path(tmp)
            (folder / 'before.docx').write_bytes(before)
            if after is not None:
                (folder / 'after.docx').write_bytes(after)
            # Use this runtime and an explicit package root. Never import from the temporary folder.
            command = [sys.executable, '-I', '-c',
                       'import sys; sys.path.insert(0, sys.argv[1]); '
                       'from course_review.native import _worker; raise SystemExit(_worker(sys.argv[2]))',
                       str(Path(__file__).resolve().parents[1]), mode]
            try:
                worker = subprocess.run(command, cwd=tmp, timeout=_TIMEOUT, capture_output=True,
                                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError('Word 处理超时，请检查文档能否正常打开后重试') from exc
            if worker.returncode == 3:
                raise ValueError('Word 未检测到可对比的修订，请使用页面对照')
            if worker.returncode:
                raise RuntimeError('Word 处理失败，请确认本机 Word 已激活且文档可正常打开')
            return (folder / ('pages.pdf' if mode == 'pdf' else 'changes.docx')).read_bytes()
    except OSError as exc:
        raise RuntimeError('无法读取本机 Word 临时文件，请检查临时目录权限及磁盘空间') from exc
    finally:
        _WORD_SLOT.release()


def compare(before: bytes, after: bytes) -> bytes:
    """Return Word's tracked comparison as a separate DOCX, never a replacement version."""
    _inspect(before)
    if before == after:
        raise ValueError('两个文档内容相同，没有可生成的修订')
    _inspect(after)
    result = _run('compare', before, after)
    _inspect(result, result=True)
    return result


def pdf(data: bytes) -> bytes:
    """Export a paginated PDF using the local Word layout engine."""
    _inspect(data)
    result = _run('pdf', data)
    if not result.startswith(b'%PDF-') or not result.rstrip().endswith(b'%%EOF'):
        raise ValueError('Word 未生成完整的 PDF，请重试')
    return result
