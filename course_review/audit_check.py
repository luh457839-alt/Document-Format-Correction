"""Run the same approval and recovery exercise against a configured provider."""
import argparse
from base64 import b64decode
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from fastapi.testclient import TestClient

from .agent import DEFAULT_INSTRUCTION, configure_provider
from .package import check_package
from .perception import scan
from .web import app


def _attributes(data):
    result = {}
    for row in scan(Document(BytesIO(data))):
        result[row['id']] = {key:row[key] for key in (
            'text','size','font','align','indent','line','bold','before','after','level','num_id','ilvl')}
    return result


def _changes(before, after):
    if before.keys() != after.keys():
        raise ValueError('段落锚点不一致')
    return {(key, 'role' if field == 'level' else field)
            for key, row in before.items() for field, value in row.items() if value != after[key][field]}


def run(client, source):
    data = source.read_bytes()
    baseline = _attributes(data)
    labels = json.loads(source.with_suffix('.json').read_bytes())
    checkpoints = []

    def receive(response, stage):
        response.raise_for_status()
        value = response.json()
        audit = value['audit']
        if not audit['ok']:
            raise RuntimeError('、'.join(audit['errors']))
        output = b64decode(value['docx'])
        check_package(output)
        if sha256(output).hexdigest() != audit['output_sha256']:
            raise ValueError('下载摘要与审计不一致')
        if stage != 'hybrid' and (audit['calls'] or audit['tokens']):
            raise ValueError('续审期间重复消耗模型资源')
        changed = _changes(baseline, _attributes(output))
        logged = {(op['target'],op['field']) for op in audit['operations'] if op['verified']}
        if changed - logged:
            raise ValueError(f'存在未记账的属性变化 {changed - logged}')
        checkpoints.append(dict(stage=stage, version=audit['version'], status=audit['status'],
                                sha256=audit['output_sha256'], calls=audit['calls'], tokens=audit['tokens'],
                                counts=audit['operation_counts'], measured_changes=len(changed),
                                covered=len(changed & logged), gates=audit['gates']))
        return audit, output

    def submit(parent, decisions, stage, **extra):
        request = dict(parent_id=parent['version_id'], decisions=json.dumps(decisions), **extra)
        return receive(client.post('/api/review',data=request),stage)

    def restore(target,parent,stage):
        path = '/api/versions/' + target + '/restore'
        return receive(client.post(path,json={'parent_id':parent['version_id']}),stage)

    first, partial = receive(client.post('/api/review',files={'file':(source.name,data)},
                data=dict(instruction=DEFAULT_INSTRUCTION,use_model=True,mode='hybrid')), 'hybrid')
    suggestions = [dict(id=r['id'], model=r['model_role'], expected=labels[r['id']],
                        applied=r['applied_role']) for r in first['rows'] if 'model_role' in r]
    if any(op['status']=='applied' and op['risk']!='low' for op in first['operations']):
        raise ValueError('风险模式越权应用')
    # Use the fixture labels only after the first pass, as a reproducible human correction.
    overrides = {r['id']: labels[r['id']] for r in first['rows']
                 if 'model_role' in r and labels[r['id']] > 0}
    plan, inspected = submit(first, {}, 'inspect', mode='inspect', overrides=json.dumps(overrides))
    if inspected != data:
        raise ValueError('仅审查输出发生变化')
    votes = {op['id']:'approve' for op in plan['operations']}
    approved, candidate = submit(plan,votes,'approve',mode='preapprove')
    operation = next(op for op in approved['operations'] if op['field']=='size' and op['verified']
                     and labels[op['target']]==0)
    votes[operation['id']] = 'reject'
    one, modified = submit(approved,votes,'undo_size')
    key = operation['target']
    current = _attributes(modified)
    expected = _attributes(candidate)
    expected[key]['size'] = baseline[key]['size']
    if current != expected:
        raise ValueError('撤销字号导致其他属性变化')
    for op in approved['operations']:
        if op['target']==key:
            votes[op['id']] = 'reject'
    paragraph, modified = submit(one,votes,'undo_paragraph')
    expected[key]=baseline[key]
    if _attributes(modified) != expected:
        raise ValueError('段落恢复不一致')
    rejected, pristine = submit(paragraph,dict.fromkeys(votes,'reject'),'reject_all')
    original, restored = restore(first['original_version_id'],rejected,'restore_v0')
    replay, replayed = restore(approved['version_id'],original,'redo')
    if pristine != data or restored != data or replayed != candidate:
        raise ValueError('恢复字节不一致')
    return dict(timestamp=datetime.now(timezone.utc).isoformat(), provider=first['provider'],model=first['model'],
                source=source.name, original_sha256=sha256(data).hexdigest(), suggestions=suggestions,
                rules_exact=first['proposed_rules']==first['rules'], warnings=first['warnings'],
                hybrid_operations=first['operations'], corrected_for_test=overrides, stages=checkpoints)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args=configure_provider(parser)
    if args.output.exists():
        parser.error('请指定新的结果文件')
    source=Path(__file__).with_name('experiments')/'synthetic'/'course_42_002.docx'
    with TemporaryDirectory() as folder:
        os.environ['COURSE_CHECKPOINT_DB']=str(Path(folder)/'audit.sqlite3')
        with TestClient(app) as client:
            report=run(client,source)
    args.output.parent.mkdir(exist_ok=True,parents=True)
    with args.output.open('x',encoding='utf-8') as stream:
        json.dump(report,stream,ensure_ascii=False,indent=2)
    print(report['model'],report['suggestions'],[(s['stage'],s['counts']) for s in report['stages']])


if __name__=='__main__':
    main()
