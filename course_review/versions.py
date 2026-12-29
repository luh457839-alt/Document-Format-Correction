"""Local immutable review snapshots. Only the workflow owns live graph checkpoints."""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4


_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    document_id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    original BLOB NOT NULL,
    template BLOB,
    instruction TEXT NOT NULL,
    use_model INTEGER NOT NULL,
    original_version_id TEXT UNIQUE NOT NULL,
    digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
    version_id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents,
    version INTEGER NOT NULL,
    parent_id TEXT REFERENCES versions,
    created_at TEXT NOT NULL,
    output BLOB NOT NULL,
    audit TEXT NOT NULL,
    digest TEXT NOT NULL,
    request_id TEXT UNIQUE,
    UNIQUE (document_id, version)
);
CREATE TABLE IF NOT EXISTS failures (
    failure_id TEXT PRIMARY KEY,
    document_id TEXT REFERENCES documents,
    parent_id TEXT REFERENCES versions,
    created_at TEXT NOT NULL,
    audit TEXT NOT NULL,
    digest TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS failure_document ON failures(document_id, created_at);
"""


def _path():
    checkpoint = Path(os.environ.get('COURSE_CHECKPOINT_DB', 'output/course_review.sqlite3'))
    return checkpoint.with_name(checkpoint.name + '.versions.sqlite3')


@contextmanager
def _database(write=False):
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        db = sqlite3.connect(path, timeout=30)
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            db.executescript(_SCHEMA)
            with db:
                # Allocate numbers only after acquiring the SQLite writer lock.
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                yield db
        finally:
            db.close()
    except sqlite3.Error as exc:
        raise ValueError('无法读取或写入本地版本库') from exc


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError('审计记录须为可序列化的 JSON') from exc


def _hash(data):
    if data is None:
        return None
    if not isinstance(data, bytes):
        raise ValueError('快照内容不是有效的字节数据')
    return sha256(data).hexdigest()


_SECRET = re.compile(r'api[_-]?key|authorization|password|credential|secret|access[_-]?token|refresh[_-]?token|'
                     r'key[_-]?file|cookie|^token$|^headers$', re.I)
_MASK = re.compile(r'\bsk-[\w-]{8,}|\bBearer\s+[\w.\-+/=]+|'
                   r'\b(?:api[_-]?key|password|access_token)\s*[:=]\s*[^\s&]+', re.I)


def _clean(value):
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items() if not _SECRET.search(str(key))}
    if isinstance(value, (tuple, list)):
        return [_clean(item) for item in value]
    if isinstance(value, str):
        return _MASK.sub('[已隐藏]', value)
    return value


def _digest(*fields):
    return _hash(_json(fields).encode('utf-8'))


def _document_digest(document):
    return _digest(document['document_id'], document['filename'], _hash(document['original']),
                   _hash(document['template']), document['instruction'], document['use_model'],
                   document['original_version_id'])


def _snapshot_digest(row):
    return _digest(row['version_id'], row['document_id'], row['version'], row['parent_id'],
                   row['created_at'], _hash(row['output']), row['audit'], row['request_id'])


def _check_review(original, template, audit, output):
    gates = audit.get('gates')
    if (audit.get('ok') is not True or audit.get('status') == 'failed' or not original or not output
            or not isinstance(gates, dict)
            or any(gates.get(key) is not True for key in ('schema', 'fingerprint', 'effective'))):
        raise ValueError('只允许保存已通过三重校验的版本')
    if (audit.get('input_sha256') != _hash(original) or audit.get('output_sha256') != _hash(output)
            or audit.get('template_sha256') != _hash(template)):
        raise ValueError('原件、模板或输出与审计摘要不一致')
    if audit.get('mode') == 'inspect' and output != original:
        raise ValueError('仅审查模式应返回原件')


def _document(db, document_id):
    row = db.execute('SELECT * FROM documents WHERE document_id=?', (document_id,)).fetchone()
    if row is None or row['digest'] != _document_digest(row):
        raise ValueError('原件或模板快照校验失败')
    return row


def _read(row):
    if row['digest'] != _snapshot_digest(row):
        raise ValueError('版本内容或审计记录校验失败')
    audit = json.loads(row['audit'])
    if audit['output_sha256'] != _hash(row['output']):
        raise ValueError('存储内容与审计摘要不一致')
    return audit


def _load(db, version_id):
    row = db.execute('SELECT * FROM versions WHERE version_id=?', (version_id,)).fetchone()
    if row is None:
        raise KeyError('未找到指定版本')
    audit = _read(row)
    doc = _document(db, row['document_id'])
    if (audit['input_sha256'] != _hash(doc['original']) or audit.get('template_sha256') != _hash(doc['template'])
            or audit['original_version_id'] != doc['original_version_id']):
        raise ValueError('版本与原始文档校验不一致')
    return dict(original=doc['original'], template=doc['template'], instruction=doc['instruction'],
                use_model=bool(doc['use_model']), filename=doc['filename'], audit=audit, output=row['output'])


def load(version_id: str) -> dict:
    with _database() as db:
        return _load(db, version_id)


def _insert(db, document_id, original_id, parent_id, audit, output, request_id=None):
    if request_id:
        previous = db.execute('SELECT * FROM versions WHERE request_id=?', (request_id,)).fetchone()
        if previous:
            return _read(previous)
    version = db.execute('SELECT COALESCE(MAX(version),-1)+1 FROM versions WHERE document_id=?',
                         (document_id,)).fetchone()[0]
    meta = dict(version_id=uuid4().hex if version else original_id, document_id=document_id,
                version=version, parent_id=parent_id, created_at=datetime.now(timezone.utc).isoformat())
    enriched = dict(audit, **meta, original_version_id=original_id, output_sha256=_hash(output))
    row = dict(meta, output=output, audit=_json(enriched), request_id=request_id)
    row['digest'] = _snapshot_digest(row)
    db.execute('''INSERT INTO versions VALUES
                  (:version_id,:document_id,:version,:parent_id,:created_at,:output,:audit,:digest,:request_id)''', row)
    return enriched


def _original_audit(audit):
    # The initial diagnosis is reusable, but the original has no applied changes.
    baseline = dict(audit, status='original', gates={}, attempts=0, calls=0, tokens=0, elapsed_ms=0,
                    reused=False, evidence={}, history=[], special_changes=[], special_pending=[],
                    removed_prefixes={}, number_additions={}, overrides={}, numbers={}, pending=[],
                    execution_compliance='原件', template_compliance='未执行')
    baseline.update(edits={}, approval_count=0, applied_count=0, invalidated=[], reusable_ids=[])
    baseline['rows'] = [dict(row, applied_role=row.get('level')) for row in audit.get('rows', [])]
    baseline['operations'] = [dict(op, status='rejected', decision='reject', verified=False, actual=op.get('before'))
                              for op in audit.get('operations', [])]
    for op in baseline['operations']:
        if op.get('field') == 'role':
            op['actual_style'] = op.get('before_style')
    baseline['decisions'] = {op['id']: 'reject' for op in baseline['operations']}
    baseline['operation_counts'] = {'rejected': len(baseline['operations'])} if baseline['operations'] else {}
    return baseline


def _retry(db, request_id, parent_id, original, template, instruction, use_model, filename, audit):
    previous = db.execute('SELECT version_id FROM versions WHERE request_id=?', (request_id,)).fetchone()
    if previous is None:
        return None
    stored = _load(db, previous['version_id'])
    saved = stored['audit']
    expected_parent = parent_id if parent_id is not None else saved['original_version_id']
    choices = ('mode', 'model', 'provider', 'decisions', 'overrides', 'numbers', 'edits', 'output_sha256',
               'manual_base_sha256', 'source_version_id', 'request_digest')
    if (saved['parent_id'] != expected_parent or stored['original'] != original or stored['template'] != template
            or stored['instruction'] != instruction or stored['use_model'] != use_model
            or (parent_id is None and stored['filename'] != _clean(filename))
            or any(saved.get(key) != audit.get(key) for key in choices)):
        raise ValueError('同一请求标识不能用于不同的版本或审批内容')
    return saved


def find_request(request_id):
    with _database() as db:
        row = db.execute('SELECT version_id FROM versions WHERE request_id=?',
                         (_digest('request', request_id),)).fetchone()
        return _load(db, row['version_id']) if row else None


def save(original: bytes, template: bytes | None, instruction: str, use_model: bool,
         filename: str, audit: dict, output: bytes, parent_id: str | None = None,
         *, review_request_id: str | None = None) -> dict:
    _check_review(original, template, audit, output)
    if _clean(instruction) != instruction:
        raise ValueError('请移除排版要求中的凭据')
    audit = _clean(audit)
    for field in ('restored_from', 'restored_version', 'document_id', 'version', 'parent_id',
                  'original_version_id', 'version_id', 'created_at'):
        audit.pop(field, None)
    with _database(write=True) as db:
        if audit.get('mode') == 'manual':
            base = _load(db, parent_id)['output'] if parent_id else original
            if audit.get('manual_base_sha256') != _hash(base) or audit.get('resume_id'):
                raise ValueError('手动稿与保存的基础版本不一致')
        if audit.get('source_version_id'):
            source = _load(db, audit['source_version_id'])
            if source['output'] != original or source['audit'].get('mode') != 'manual':
                raise ValueError('重新审查的输入与源手动稿不一致')
        request_id = None
        if review_request_id:
            request_id = _digest('request', review_request_id)
            previous = _retry(db, request_id, parent_id, original, template, instruction, use_model, filename, audit)
            if previous:
                return previous
        if parent_id is None:
            doc = dict(document_id=uuid4().hex, filename=_clean(filename), original=original,
                       template=template, instruction=instruction, use_model=int(use_model),
                       original_version_id=uuid4().hex)
            doc['digest'] = _document_digest(doc)
            db.execute('''INSERT INTO documents VALUES
                       (:document_id,:filename,:original,:template,:instruction,:use_model,
                        :original_version_id,:digest)''', doc)
            parent_id = doc['original_version_id']
            _insert(db, doc['document_id'], parent_id, None, _original_audit(audit), original)
        else:
            parent = _load(db, parent_id)
            if (parent['original'], parent['template'], parent['instruction'], parent['use_model']) != (
                    original, template, instruction, use_model):
                raise ValueError('原件、模板、规范或模型开关与父版本不一致')
            doc = parent['audit']
        request_id = request_id or _digest('review', parent_id, audit)
        return _insert(db, doc['document_id'], doc['original_version_id'], parent_id, audit, output, request_id)


def history(document_id=None) -> list[dict]:
    sql = 'SELECT * FROM versions'
    params = ()
    if document_id is not None:
        sql += ' WHERE document_id=?'
        params = (document_id,)
    with _database() as db:
        names, records = {}, []
        for row in db.execute(sql + ' ORDER BY rowid DESC', params):
            audit = _read(row)
            key = row['document_id']
            if key not in names:
                names[key] = _document(db, key)['filename']
            records.append(dict(filename=names[key], document_id=key, version_id=row['version_id'],
                                version=row['version'], parent_id=row['parent_id'], created_at=row['created_at'],
                                status=audit.get('status'), sha256=audit['output_sha256'],
                                restored_from=audit.get('restored_from'), mode=audit.get('mode')))
        return records


def restore(version_id: str, parent_id: str) -> dict:
    with _database(write=True) as db:
        parent = _load(db, parent_id)['audit']
        target = _load(db, version_id)
        audit = target['audit']
        document_id = parent['document_id']
        if document_id != audit['document_id']:
            raise ValueError('不能跨文档恢复')
        # Checkpoints are bound to the immutable upload and settings, not the output bytes.
        manual = audit.get('mode') == 'manual'
        if manual:
            resume_id = None
        elif audit['version'] == 0:
            resume_id = parent.get('resume_id') or audit.get('resume_id')
        else:
            resume_id = audit.get('resume_id') or parent.get('resume_id')
        if not resume_id and not manual:
            for row in db.execute('SELECT * FROM versions WHERE document_id=? ORDER BY version DESC',
                                  (document_id,)):
                earlier = _read(row)
                if earlier.get('mode') == 'manual':
                    continue
                resume_id = earlier.get('resume_id')
                if resume_id:
                    break
        restored = dict(audit, restored_from=version_id, restored_version=audit['version'],
                        status='restored', calls=0, tokens=0, elapsed_ms=0, attempts=0,
                        history=[], reused=bool(resume_id), resume_id=resume_id)
        return _insert(db, document_id, parent['original_version_id'], parent_id, restored,
                       target['output'], _digest('restore', parent_id, version_id))


def record_failure(parent_id, audit):
    clean = _clean(audit)
    with _database(write=True) as db:
        document_id = _load(db, parent_id)['audit']['document_id'] if parent_id is not None else None
        fields = (uuid4().hex, document_id, parent_id, datetime.now(timezone.utc).isoformat(), _json(clean))
        db.execute('INSERT INTO failures VALUES (?,?,?,?,?,?)', (*fields, _digest(*fields)))


def failures(document_id) -> list[dict]:
    with _database() as db:
        records = []
        for row in db.execute('SELECT * FROM failures WHERE document_id IS ? ORDER BY rowid DESC', (document_id,)):
            if row['digest'] != _digest(*tuple(row)[:-1]):
                raise ValueError('失败记录校验失败')
            audit = json.loads(row['audit'])
            records.append(dict(failure_id=row['failure_id'], document_id=document_id,
                                parent_id=row['parent_id'], created_at=row['created_at'],
                                status='failed', errors=audit.get('errors', []), mode=audit.get('mode'),
                                attempts=audit.get('attempts', 0), calls=audit.get('calls', 0),
                                tokens=audit.get('tokens'), gates=audit.get('gates', {})))
        return records
