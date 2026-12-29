"""Independent synthetic holdout and human adjudication for report paragraphs."""

import argparse
import csv
import json
from collections import Counter
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt


TOPICS = [
    ('仓储盘点', '货位编号', '重复扫描'), ('无人机巡检', '航点坐标', '定位漂移'),
    ('网络流量分析', '会话标识', '报文乱序'), ('校园能耗监测', '电表地址', '采样中断'),
    ('移动端记账', '账单编号', '金额舍入'), ('气象观测', '站点代码', '传感器失联'),
    ('语音检索', '片段索引', '背景噪声'), ('停车诱导', '入口编号', '车位冲突'),
    ('温室灌溉', '阀门地址', '水压波动'), ('共享单车调度', '车辆编码', '坐标偏差'),
    ('工业相机标定', '帧序号', '镜头畸变'), ('列车运行仿真', '车次编号', '信号延迟'),
]
ID = qn('w14:paraId')
FIXED = ['file', 'anchor', 'text', 'proposed', 'source_sha256']
FIELDS = FIXED + ['reviewer', 'role', 'decision', 'judge', 'final', 'reason']
ROLES = {'-1', '0', '1', '2', '3'}


def _digest(data):
    return sha256(data).hexdigest()


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()


def _package(doc):
    # python-docx normally timestamps every ZIP entry at save time.
    raw, stable = BytesIO(), BytesIO()
    doc.save(raw)
    with ZipFile(raw) as source, ZipFile(stable, 'w') as target:
        for name in sorted(source.namelist()):
            info = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.create_system = 0
            target.writestr(info, source.read(name), compress_type=ZIP_DEFLATED)
    return stable.getvalue()


def _chart(values):
    from matplotlib.figure import Figure

    figure = Figure(figsize=(4, 1.4), layout='tight')
    ax = figure.subplots()
    ax.plot(range(1, 6), values, marker='o', color='#10675b')
    ax.set(xticks=range(1, 6), ylabel='ms', ylim=(0, max(values) * 1.2))
    image = BytesIO()
    figure.savefig(image, format='png', dpi=110)
    image.seek(0)
    return image


def _report(index, rng, topic, *, semantics='v1'):
    name, field, error = topic
    dirty = index % 2 == 1
    doc = Document()
    doc.core_properties.title = name + '课程设计报告'
    doc.sections[0].header.paragraphs[0].text = name + '实验记录'
    doc.sections[0].footer.paragraphs[0].text = '计算机应用课程设计'
    labels = {}
    normal = doc.styles['Normal']
    normal.font.name = '宋体'
    normal.element.rPr.rFonts.set(qn('w:eastAsia'), '宋体')
    normal.font.size = Pt(12)
    normal.paragraph_format.line_spacing = 1.5
    for level, size in enumerate((16, 14, 12), 1):
        style = doc.styles[f'Heading {level}']
        style.font.name = '黑体'
        style.font.size = Pt(size)
        style.font.bold = True
        fonts = style.element.rPr.rFonts
        fonts.set(qn('w:eastAsia'), '黑体')
        for slot in ('asciiTheme', 'hAnsiTheme', 'eastAsiaTheme'):
            fonts.attrib.pop(qn('w:' + slot), None)
        style.paragraph_format.alignment = (WD_ALIGN_PARAGRAPH.CENTER if level == 1
                                            else WD_ALIGN_PARAGRAPH.LEFT)
    if dirty:
        custom = doc.styles.add_style('实验小节', WD_STYLE_TYPE.PARAGRAPH)
        custom.base_style = normal
        custom.font.bold = True
        custom.font.size = Pt(13)

    def add(text, role=0, style='Normal'):
        paragraph = doc.add_paragraph(text, style)
        key = f'{(index + 1) * 65536 + len(labels) + 1:08X}'
        paragraph._p.set(ID, key)
        labels[key] = role
        return paragraph

    def heading(title, *path):
        level = len(path)
        numbering = index // 2 % 3
        prefix = '.'.join(map(str, path)) + ' '
        if numbering == 1 and level == 1:
            prefix = '第' + '一二三四'[path[0] - 1] + '章 '
        if numbering == 2 or level == 3 and path[-1] == 2:
            prefix = ''
        p = add(prefix + title, level, f'Heading {level}')
        if not dirty:
            return
        if level == 2 and path[0] == 1:
            p.style = custom
        else:
            if path != (2,):
                p.style = normal
            run = p.runs[0]
            run.font.name = 'Arial'
            run._r.rPr.rFonts.set(qn('w:eastAsia'), '楷体')
            run.font.size = Pt(rng.choice([10.5, 13, 15, 18]))
            run.bold = rng.choice([True, False])
            p.alignment = rng.choice([WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.CENTER])

    first = rng.choice(['问题定义', '项目范围', '场景与约束'])
    second = rng.choice(['原型实现', '执行流程', '处理策略'])
    add('目 录', -1)
    add(first + '\t2', -1)
    add(second + '…………3', -1)
    heading(first, 1)
    doc.paragraphs[-1].paragraph_format.page_break_before = True
    add(f'本次实验以{name}为对象，比较正常输入和{error}两种情况下的处理结果。')
    heading(rng.choice(['输入契约', '数据边界', '采集约定']), 1, 1)
    add(f'每条输入都包含{field}、时间戳和来源标记。缺失字段会降低回放结果的可信度。')
    heading('有效记录判定', 1, 1, 1)
    add(f'连续两次读取到相同的{field}时，按时间戳确定样本顺序。')
    body_item = 0 if semantics == 'v2' else -1
    add('1）记录初次采集时间', body_item)
    add('2）比对上一次返回值', body_item)
    heading('异常样本处置', 1, 1, 2)
    p = add('特别说明：', body_item)
    p.runs[0].bold = True
    p.add_run(f'出现{error}时保留原始输入，便于离线回放。')
    add('先写入隔离区，再由操作人员决定是否重新计算。')
    heading(second, 2)
    doc.paragraphs[-1].paragraph_format.page_break_before = True
    add(f'处理程序为每个{field}维护一个最近访问窗口，窗口大小固定为 {rng.choice([8,16,32])}。')
    heading(rng.choice(['状态维护', '窗口更新', '缓存策略']), 2, 1)
    add('装载初始样本', body_item, 'List Number')
    add('核验输出顺序', body_item, 'List Number')
    p = add('窗口扫描由 ')
    p.add_run('Iterator').italic = True
    p.add_run(' 完成，遍历过程中最多执行 n')
    p.add_run('2').font.superscript = True
    p.add_run(' 次比较。')
    heading('代价估算', 2, 1, 1)
    p = add('单次处理时间由排队时间与计算时间组成。')
    math = OxmlElement('m:oMath')
    run = OxmlElement('m:r')
    token = OxmlElement('m:t')
    token.text = 'T = t₁ + t₂'
    run.append(token)
    math.append(run)
    p._p.append(math)
    if index // 2 % 2:
        for line in ['struct Sample {', '    int value;', '};']:
            add(line, -1)
    heading(rng.choice(['性能观测', '回放结果', '误差与改进']), 3)
    doc.paragraphs[-1].paragraph_format.page_break_before = True
    values = [rng.randint(12, 80) for _ in range(5)]
    p = add(f'模拟回放共五轮，最慢一轮耗时 {max(values)} 毫秒。')
    if dirty:
        p.runs[0].font.size = Pt(16)
        p.runs[0].bold = True
    heading('响应时间', 3, 1)
    doc.add_picture(_chart(values), width=Inches(4))
    add('图1 五轮模拟回放耗时', -1)
    table = doc.add_table(rows=2, cols=6, style='Table Grid')
    for column, value in enumerate(values, 1):
        table.cell(0, column).text = str(column)
        table.cell(1, column).text = str(value)
    table.cell(0, 0).text = '轮次'
    table.cell(1, 0).text = '毫秒'
    add(f'五轮的平均耗时为 {sum(values) / 5:.1f} 毫秒。结果只覆盖本组模拟输入。')
    if index // 2 % 3 == 0:
        heading('重复性检查', 3, 1, 1)
        add('五轮测试都从同一份输入快照开始，进程间不共享缓存。')
    heading('后续工作', 3, 2)
    add(f'下一轮将调整{error}的出现频率，进一步观察{name}的稳定性。')
    return _package(doc), labels


def _fixed_rows(filename, data, labels):
    doc = Document(BytesIO(data))
    digest = _digest(data)
    rows = {}
    for p in doc.paragraphs:
        if not p.text.strip():
            continue
        key = p._p.get(ID)
        if key in rows or key not in labels or str(labels[key]) not in ROLES:
            raise ValueError(f'{filename} 段落 ID 或标签无效')
        rows[key] = dict(file=filename, anchor='P' + key, text=p.text.replace('\t', '⇥'),
                         proposed=str(labels[key]), source_sha256=digest)
    if not rows or rows.keys() != labels.keys():
        raise ValueError(f'{filename} 段落标签覆盖异常')
    return list(rows.values())


def generate(folder, count=12, seed=122930):
    if not 1 <= count <= 32767:
        raise ValueError('文档数应在 1 到 32767 之间')
    rng = Random(seed)
    topics = list(TOPICS)
    rng.shuffle(topics)
    if folder.exists():
        raise FileExistsError(folder)
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder.parent) as temp:
        base = Path(temp) / 'holdout'
        (base / 'data').mkdir(parents=True)
        rows = []
        files = []
        for index in range(count):
            kind = 'dirty' if index % 2 else 'normal'
            stem = f'{index + 1:03d}_{kind}'
            data, labels = _report(index, rng, topics[index % len(topics)])
            raw = _json(labels)
            (base / 'data' / (stem + '.docx')).write_bytes(data)
            (base / 'data' / (stem + '.json')).write_bytes(raw)
            rows.extend(_fixed_rows(stem + '.docx', data, labels))
            files.append(dict(stem=stem, docx=_digest(data), labels=_digest(raw)))
        manifest = _json(dict(seed=seed, count=count, files=files))
        (base / 'manifest.json').write_bytes(manifest)
        (base / 'manifest.sha256').write_bytes(_digest(manifest).encode())
        with (base / 'review.csv').open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        base.rename(folder)


def is_word_owner_file(path):
    return path.name.startswith('~$') and path.suffix.lower() == '.docx' and path.is_file()


def _checked_pairs(folder):
    raw = (folder / 'manifest.json').read_bytes()
    if _digest(raw) != (folder / 'manifest.sha256').read_text().strip():
        raise ValueError('清单哈希不匹配')
    manifest = json.loads(raw)
    files = manifest['files']
    expected = {entry['stem'] + ext for entry in files for ext in ('.docx', '.json')}
    actual = {path.name for path in (folder / 'data').iterdir() if not is_word_owner_file(path)}
    if not files or len(files) != manifest['count'] or len(expected) != len(files) * 2 or expected != actual:
        raise ValueError('清单与样本目录不符')
    docs, fixed = {}, {}
    for entry in files:
        stem = entry['stem']
        filename = stem + '.docx'
        data = (folder / 'data' / filename).read_bytes()
        labels = (folder / 'data' / (stem + '.json')).read_bytes()
        if _digest(data) != entry['docx'] or _digest(labels) != entry['labels']:
            raise ValueError(f'{stem} 样本或标签哈希不匹配')
        docs[filename] = data
        for row in _fixed_rows(filename, data, json.loads(labels)):
            fixed[filename, row['anchor']] = row
    return manifest, docs, fixed


def evaluation_pairs(folder, semantics):
    """Recreate role assignments from the generator, independently of review or prediction."""
    if semantics not in ('v1', 'v2'):
        raise ValueError('未知标签版本')
    manifest, docs, fixed = _checked_pairs(folder)
    rng = Random(manifest['seed'])
    topics = list(TOPICS)
    rng.shuffle(topics)
    for index, (name, data) in enumerate(docs.items()):
        regenerated, labels = _report(index, rng, topics[index % len(topics)], semantics=semantics)
        # Ignore ZIP and rasterizer metadata, while checking every source text and anchor.
        for row in _fixed_rows(name, regenerated, labels):
            original = fixed.pop((name, row['anchor']), None)
            if not original or row['text'] != original['text']:
                raise ValueError(f'{name} 生成器与冻结样本不匹配')
        yield name, data, labels
    if fixed:
        raise ValueError('生成器未覆盖所有冻结段落')


def _checked(folder):
    _, docs, fixed = _checked_pairs(folder)
    with (folder / 'review.csv').open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != FIELDS:
            raise ValueError('复核表表头不匹配')
        rows = list(reader)
    for row in rows:
        original = fixed.pop((row['file'], row['anchor']), None)
        if not original or None in row or None in row.values() or any(row[k] != original[k] for k in FIXED):
            raise ValueError(f"{row['file']} {row['anchor']} 重复、固定字段变更或缺列")
    if fixed:
        raise ValueError('复核表缺行')
    return docs, rows


def check(folder):
    docs, rows = _checked(folder)
    return dict(documents=len(docs), paragraphs=len(rows), proposed=Counter(r['proposed'] for r in rows))


def _decision(row):
    ref = row['file'] + ' ' + row['anchor']
    if not row['reviewer'].strip() or row['role'] not in ROLES or row['decision'] not in ('通过', '争议'):
        raise ValueError(f'{ref} 待复核')
    judge = row['judge'].strip()
    if row['decision'] == '通过' and row['role'] == row['proposed']:
        if judge or row['final']:
            raise ValueError(f'{ref} 通过项不应填裁决栏')
        return int(row['role'])
    if (row['decision'] != '争议' or not judge or judge.casefold() == row['reviewer'].strip().casefold()
            or row['final'] not in ROLES or not row['reason'].strip()):
        raise ValueError(f'{ref} 需标为争议并由另一人填写裁决、理由')
    return int(row['final'])


def verify(folder, export=None):
    docs, rows = _checked(folder)
    decisions = {filename: {} for filename in docs}
    for row in rows:
        decisions[row['file']][row['anchor'][1:]] = _decision(row)
    if export is not None:
        if export.exists() or folder.resolve() in export.resolve().parents:
            raise ValueError('导出路径须为原样本目录之外的新目录')
        export.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=export.parent) as temp:
            base = Path(temp) / 'approved'
            base.mkdir()
            for filename, data in docs.items():
                path = base / filename
                path.write_bytes(data)
                path.with_suffix('.json').write_bytes(_json(decisions[filename]))
            base.rename(export)
    return dict(documents=len(docs), reviewed=len(rows), disputed=sum(r['decision'] == '争议' for r in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('generate', 'check', 'verify'):
        command = commands.add_parser(name)
        command.add_argument('folder', type=Path)
        if name == 'generate':
            command.add_argument('--seed', type=int, default=122930)
            command.add_argument('--count', type=int, default=12)
        elif name == 'verify':
            command.add_argument('--export', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'generate':
            generate(args.folder, args.count, args.seed)
        result = verify(args.folder, args.export) if args.command == 'verify' else check(args.folder)
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(result))


if __name__ == '__main__':
    main()
