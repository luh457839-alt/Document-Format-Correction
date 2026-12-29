"""Local model connections. Only the selected site's private client receives its key."""
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import sqlite3
import sys
from threading import RLock
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import httpx
from fastapi import HTTPException

from .agent import valid_model_id

PRESETS = (
    dict(name='APIZN', base_url='https://ai.apizn.com/v1', model='gpt-5.6-luna'),
    dict(name='DeepSeek', base_url='https://api.deepseek.com', model='deepseek-flash'),
    dict(name='OpenAI', base_url='https://api.openai.com/v1', model=''),
)
LOCAL = {'localhost', '127.0.0.1', '::1'}
PERSISTENT_KEYS = sys.platform == 'win32'
_session_keys = {}
_lock = RLock()


@dataclass(frozen=True)
class Site:
    id: str
    name: str
    base_url: str
    model: str
    temperature: float
    timeout: int
    method: str
    api_key: str = field(repr=False)

    def public(self):
        return dict(id=self.id, name=self.name, base_url=self.base_url, model=self.model,
                    temperature=self.temperature, timeout=self.timeout, method=self.method,
                    has_key=bool(self.api_key))


def _base_url(raw):
    raw = raw.strip().rstrip('/')
    if not raw or len(raw) > 512 or re.search(r'[\s\\?#@]|\bsk-', unquote(raw), re.I):
        raise HTTPException(422, '请填写 API 基础地址，移除账号、密钥、查询参数和片段。')
    try:
        url = httpx.URL(raw)
    except (httpx.InvalidURL, ValueError):
        raise HTTPException(422, 'API 地址格式有误。') from None
    if not url.host or url.scheme not in ('http', 'https') or not url.is_absolute_url:
        raise HTTPException(422, '请填写完整的 HTTP 或 HTTPS 接口地址。')
    if url.scheme == 'http' and url.host not in LOCAL:
        raise HTTPException(422, '线上站点请使用 HTTPS，本机服务可以使用 HTTP。')
    if url.path.endswith(('/chat/completions', '/models', '/responses')):
        raise HTTPException(422, '请填写 API 根地址，例如 https://example.com/v1。')
    return str(url).rstrip('/')


def startup_site(config):
    """Public description only. The CLI secret is resolved exclusively by Adviser()."""
    provider = config['provider']
    if provider:
        endpoint = next(p['base_url'] for p in PRESETS if p['name'] == provider)
    else:
        raw = os.getenv('COURSE_BASE_URL') or os.getenv('OPENAI_BASE_URL') or 'https://api.openai.com/v1'
        try:
            endpoint = _base_url(raw)
        except HTTPException:
            endpoint = ''
    return dict(id='default', name=provider or 'OpenAI 兼容接口', base_url=endpoint,
                model=config['model'], temperature=0, timeout=120,
                method=os.getenv('COURSE_METHOD', 'function_calling'),
                has_key=bool(provider or os.getenv('COURSE_API_KEY') or os.getenv('OPENAI_API_KEY')))


def _validate_key(value):
    if not re.fullmatch(r'[!-~]{1,4096}', value):
        raise HTTPException(422, '请提供单个 API Key，移除空格、换行或额外文字。')
    return value


def _protect(site):
    if not site.api_key or not PERSISTENT_KEYS:
        return None
    try:
        import win32crypt
        return win32crypt.CryptProtectData(site.api_key.encode(), 'Course Review',
                                           site.base_url.encode(), None, None, 1)
    except Exception:
        raise HTTPException(500, 'Windows 凭据加密失败，站点未保存。') from None


def _key(row):
    if row['protected'] is None:
        return _session_keys.get(row['id'], '')
    try:
        import win32crypt
        return win32crypt.CryptUnprotectData(row['protected'], row['base_url'].encode(), None, None, 1)[1].decode()
    except Exception:
        raise HTTPException(409, '当前 Windows 用户无法读取该密钥，请编辑站点重新填写。') from None


def _path():
    database = Path(os.getenv('COURSE_CHECKPOINT_DB', 'output/course_review.sqlite3'))
    return database.with_name(database.name + '.sites.sqlite3')


@contextmanager
def _store(write=False):
    path = _path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock, closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('''CREATE TABLE IF NOT EXISTS sites (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, base_url TEXT NOT NULL, model TEXT NOT NULL,
                temperature REAL NOT NULL, timeout INTEGER NOT NULL, method TEXT NOT NULL, protected BLOB
            )''')
            if write:
                db.execute('BEGIN IMMEDIATE')
            yield db
    except (sqlite3.Error, OSError):
        raise HTTPException(500, '无法读写站点设置，请检查本机存储。') from None


def catalog(config):
    offline = os.getenv('COURSE_OFFLINE') == '1'
    items = []
    if not offline:
        if config['configured']:
            items.append(startup_site(config))
        if _path().is_file():
            with _store() as db:
                for row in db.execute('SELECT id,name,base_url,model,temperature,timeout,method, '
                                      'protected IS NOT NULL AS has_key FROM sites ORDER BY rowid'):
                    items.append(dict(dict(row), has_key=bool(row['has_key'] or row['id'] in _session_keys)))
    return dict(sites=items, offline=offline, presets=PRESETS, persistent_keys=PERSISTENT_KEYS)


def _lookup(db, site_id):
    record = db.execute('SELECT * FROM sites WHERE id=?', (site_id,)).fetchone()
    if record is None:
        raise HTTPException(409, '该站点已被修改或删除，请刷新页面重新选择。')
    return record


def connection(site_id, *, fields=None, key='', clear=False, listing=False):
    """Resolve one immutable snapshot. A draft can reuse a secret only at its saved URL."""
    if os.getenv('COURSE_OFFLINE') == '1':
        raise HTTPException(403, '服务以 --offline 启动，本次仅使用本机规则。')
    if site_id == 'default':
        raise HTTPException(422, '启动配置由服务管理，请另建站点。')
    previous = None
    if site_id != 'new':
        with _store() as db:
            previous = _lookup(db, site_id)
    if fields is None:
        if previous is None:
            raise HTTPException(422, '请填写新站点配置。')
        fields = dict(previous, model_id=previous['model'])
    base_url = _base_url(fields.get('base_url', ''))
    name = fields.get('name', '').strip()
    model = fields.get('model_id', '').strip()
    method = fields.get('method', 'function_calling')
    if not name or len(name) > 60 or re.search(r'[\x00-\x1f]|\bsk-', name, re.I):
        raise HTTPException(422, '请填写 1 至 60 字的站点名称。')
    if (model or not listing) and not valid_model_id(model):
        raise HTTPException(422, '请填写有效的模型 ID。')
    if method not in ('function_calling', 'json_schema'):
        raise HTTPException(422, '请选择支持的结构化调用方式。')
    try:
        timeout = int(fields.get('timeout', 120))
        temperature = float(fields.get('temperature', 0))
        if not 5 <= timeout <= 600 or not 0 <= temperature <= 2:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(422, '温度范围为 0 至 2，超时范围为 5 至 600 秒。') from None
    if key and clear:
        raise HTTPException(422, '请选择清除密钥或设置新密钥。')
    if key:
        key = _validate_key(key)
    elif not clear and previous is not None and previous['base_url'] == base_url:
        key = _key(previous)
    if not key and urlsplit(base_url).hostname not in LOCAL:
        raise HTTPException(422, '此地址需要单独配置 API Key，请填写或导入密钥。')
    if key and (key in (name, model) or len(key) >= 8 and key in unquote(base_url)):
        raise HTTPException(422, '请将密钥和公开的站点信息分开填写。')
    return Site(site_id, name, base_url, model, temperature, timeout, method, key)


def save(site):
    protected = _protect(site)
    new_id = uuid4().hex
    with _lock:
        with _store(write=True) as db:
            if site.id != 'new':
                _lookup(db, site.id)
                db.execute('DELETE FROM sites WHERE id=?', (site.id,))
            db.execute('INSERT INTO sites VALUES (?,?,?,?,?,?,?,?)',
                       (new_id, site.name, site.base_url, site.model, site.temperature,
                        site.timeout, site.method, protected))
        _session_keys.pop(site.id, None)
        if not PERSISTENT_KEYS and site.api_key:
            _session_keys[new_id] = site.api_key
    return dict(site.public(), id=new_id)


def delete(site_id):
    if site_id in ('default', 'new'):
        raise HTTPException(422, '请选择已保存的自定义站点。')
    with _lock:
        with _store(write=True) as db:
            _lookup(db, site_id)
            db.execute('DELETE FROM sites WHERE id=?', (site_id,))
        _session_keys.pop(site_id, None)
