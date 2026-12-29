"""Freeze online evidence with provisional labels, then re-score it after human review."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .agent import DEFAULT_INSTRUCTION, configure_provider, parse_local
from .benchmark import VARIANTS, _chart, _json, _measure, _read_pair, _summary, rescore, train
from .holdout import verify
from .workflow import review

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT / 'holdout'
SNAPSHOT = ROOT / 'experiments' / 'assistant-review'


def _sources(snapshot):
    doc = json.loads((snapshot / 'decisions.json').read_bytes())
    manifest = json.loads((SAMPLES / 'manifest.json').read_bytes())
    expected = {item['stem'] + '.docx': item['docx'] for item in manifest['files']}
    if doc['status'] != 'provisional' or expected != {k: v['sha256'] for k, v in doc['files'].items()}:
        raise ValueError('助手复核记录与原始清单不匹配')
    result = {}
    for name, item in doc['files'].items():
        data, candidates = _read_pair(SAMPLES / 'data' / name)
        labels = {key: value['role'] for key, value in item['decisions'].items()}
        if sha256(data).hexdigest() != expected[name] or labels.keys() != candidates.keys():
            raise ValueError(f'{name} 内容或锚点变化')
        result[name] = (data, labels)
    return result


def _run(name, data, labels, variant):
    start = datetime.now(timezone.utc).isoformat()
    audit, output = review(data, DEFAULT_INSTRUCTION, variant=variant, use_model=True, mode='benchmark')
    record = _measure(data, labels, audit, output, parse_local(DEFAULT_INSTRUCTION), semantics='v1')
    record.update(file=name, input_sha256=sha256(data).hexdigest(), variant=variant,
                  reference='assistant-provisional', started_at=start)
    return record


def _summarize(records, folder):
    summary = {v: _summary([r for r in records if r['variant'] == v]) for v in VARIANTS}
    (folder/'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    _chart(summary, folder/'metrics.png')
    return summary


def _records(folder, sources):
    records = {}
    for line in (folder/'evidence.jsonl').read_text(encoding='utf-8').splitlines():
        row = json.loads(line)
        if row.get('semantics', 'v1') != 'v1':
            raise ValueError('历史暂评与人工重算只接受 v1 标签版本')
        name, variant = row['file'], row['variant']
        if name not in sources or variant not in VARIANTS or (name, variant) in records:
            raise ValueError('重复或未知的评测记录')
        data, labels = sources[name]
        if (row['input_sha256'] != sha256(data).hexdigest() or row['labels'] != labels
                or row['reference'] != 'assistant-provisional' or not row['ok']
                or not row['produced'] or labels.keys() != row['predictions'].keys()
                or rescore(row, labels) != row):
            raise ValueError(f'{name} {variant} 证据不一致')
        records[name, variant] = row
    return records


def collect(folder, workers):
    if (folder/'summary.json').exists():
        raise FileExistsError('本批已有完整结果，请为新一轮指定新的目录')
    sources = _sources(SNAPSHOT)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder/'evidence.jsonl'
    records = _records(folder, sources) if path.exists() else {}
    train()
    with ThreadPoolExecutor(max_workers=workers) as pool, path.open('a', encoding='utf-8') as stream:
        jobs = [pool.submit(_run, name, data, labels, v) for name, (data, labels) in sources.items()
                for v in VARIANTS if (name, v) not in records]
        for job in as_completed(jobs):
            if job.cancelled():
                continue
            row = job.result()
            if not row['ok']:
                with (folder/'failures.jsonl').open('a', encoding='utf-8') as errors:
                    errors.write(_json(row) + '\n')
                if any('402' in msg for msg in row['errors']):
                    for pending in jobs:
                        pending.cancel()
            else:
                stream.write(_json(row) + '\n')
                stream.flush()
            print(row['file'], row['variant'], row['ok'], row['tokens'], row['errors'][:1], flush=True)
    rows = _records(folder, sources)
    if len(rows) != len(sources)*len(VARIANTS):
        raise ValueError('存在失败记录，检查 failures.jsonl 后执行同一命令补全缺项')
    _summarize(list(rows.values()), folder)


def reconcile(folder, destination):
    sources = _sources(folder)
    records = _records(folder, sources)
    if len(records) != len(sources)*len(VARIANTS):
        raise ValueError('冻结证据不完整')
    if destination.exists():
        raise FileExistsError('请使用新的结果目录')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as tmp:
        export = Path(tmp)/'approved'
        stats = verify(SAMPLES, export)
        results = Path(tmp)/'results'
        results.mkdir()
        changes, revised = [], []
        for name, (original, draft) in sources.items():
            data, final = _read_pair(export/name)
            if data != original:
                raise ValueError('复核样本与评测原文不一致')
            changes.extend(dict(file=name, anchor='P'+key, assistant=draft[key], human=value)
                           for key, value in final.items() if value != draft[key])
            for variant in VARIANTS:
                row = rescore(records[name, variant], final)
                row['reference'] = 'human-reviewed'
                revised.append(row)
        (results/'evidence.jsonl').write_text(''.join(_json(r)+'\n' for r in revised), encoding='utf-8')
        final_scores = _summarize(revised, results)
        deltas = {}
        for variant in VARIANTS:
            before = _summary([r for r in records.values() if r['variant'] == variant])
            after = final_scores[variant]
            deltas[variant] = {key: after[key] - before[key] if None not in (before[key], after[key]) else None
                               for key in ('f1', 'fa', 'hfr', 'repaired', 'false_edits')}
        comparison = dict(**stats, changes=changes, human_minus_assistant=deltas)
        (results/'differences.json').write_text(json.dumps(comparison, ensure_ascii=False, indent=2),
                                               encoding='utf-8')
        results.rename(destination)
    print('人工与暂定标签差异', len(changes))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['collect','reconcile'])
    parser.add_argument('folder', type=Path)
    parser.add_argument('--workers', type=int, default=5)
    args = configure_provider(parser)
    try:
        if args.action == 'collect':
            collect(args.folder, args.workers)
        else:
            reconcile(SNAPSHOT, args.folder)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
