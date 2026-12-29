"""Windows compatibility check for synthetic holdout DOCX pairs only."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import mkdtemp
import unicodedata

from docx import Document
from docx.oxml.ns import qn
import pymupdf as pdf


ROOT = Path(__file__).resolve().parents[1]
HOLDOUT = ROOT / 'course_review' / 'holdout'
EVIDENCE = ROOT / 'course_review' / 'experiments' / 'render'
TMP = ROOT / '.tmp'


def render_word(pairs):
    from win32com.client import DispatchEx

    app = DispatchEx('Word.Application')
    if app.Documents.Count or app.Visible:
        raise RuntimeError('未获取空白且隐藏的独立 Word 实例')
    try:
        app.AutomationSecurity = 3  # msoAutomationSecurityForceDisable
        app.DisplayAlerts = 0
        version = str(app.Build)
        for source, target in pairs:
            doc = app.Documents.Open(str(source), ConfirmConversions=False, ReadOnly=True,
                                     AddToRecentFiles=False, Visible=False, OpenAndRepair=False,
                                     NoEncodingDialog=True)
            try:
                doc.ExportAsFixedFormat(str(target), 17, OpenAfterExport=False)
            finally:
                doc.Close(SaveChanges=0)
        return version
    finally:
        app.Quit(SaveChanges=0)


def render_libreoffice(soffice, pairs, temp):
    exe = soffice.resolve(strict=True)
    base = [str(exe), '-env:UserInstallation=' + (temp / 'lo-profile').as_uri(),
            '--headless', '--norestore', '--nofirststartwizard']
    version = subprocess.run(base + ['--version'], capture_output=True, check=True, timeout=30)
    # Staged basenames include the before/after prefix, so one batch is sufficient.
    command = base + ['--convert-to', 'pdf:writer_pdf_Export', '--outdir', str(pairs[0][1].parent)]
    subprocess.run(command + [str(path) for path, _ in pairs], check=True, timeout=180,
                   stdout=subprocess.PIPE)
    return version.stdout.decode('utf-8', errors='replace').strip()


def _stage(outputs, temp):
    manifest = (HOLDOUT / 'manifest.json').read_bytes()
    if sha256(manifest).hexdigest() != (HOLDOUT / 'manifest.sha256').read_text().strip():
        raise ValueError('留出集清单校验失败')
    samples = []
    for entry in json.loads(manifest)['files']:
        filename = entry['stem'] + '.docx'
        labels = (HOLDOUT / 'data' / filename).with_suffix('.json').read_bytes()
        if sha256(labels).hexdigest() != entry['labels']:
            raise ValueError('样本标签校验失败')
        for group, directory in [('before', HOLDOUT / 'data'), ('after', outputs)]:
            path = temp / (group + '_' + filename)
            shutil.copyfile(directory / filename, path)
            digest = sha256(path.read_bytes()).hexdigest()
            if group == 'before' and digest != entry['docx']:
                raise ValueError('样本哈希不符')
            doc = Document(path)
            paragraphs = {p._p.get(qn('w14:paraId')): p.text for p in doc.paragraphs if p.text.strip()}
            if group == 'before':
                original = paragraphs
            if paragraphs != original or set(paragraphs) != set(json.loads(labels)):
                raise ValueError(f'{filename} 内容或 ID 与合成样本不匹配')
            samples.append((path, digest, json.loads(labels)))
    return samples


def _clean(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text) if not c.isspace())


def inspect(source, digest, labels, rendered):
    doc = Document(source)
    pages = [_clean(page.get_text(sort=True)) for page in rendered]
    paragraphs = [p for p in doc.paragraphs if p.text.strip()]
    missing = []
    for p in paragraphs:
        key = p._p.get(qn('w14:paraId'))
        # A match on the contents page alone cannot demonstrate a chapter was rendered.
        candidates = pages[1:] if labels[key] > 0 else pages
        if not any(_clean(p.text) in text for text in candidates):
            missing.append(key)
    images = [sum(1 for img in page.get_image_info() if pdf.Rect(img['bbox']).intersects(page.rect)
                  and img['width'] > 100 and img['height'] > 50) for page in rendered]
    problems = []
    header = _clean(doc.sections[0].header.paragraphs[0].text)
    footer = _clean(doc.sections[0].footer.paragraphs[0].text)
    content = [page.replace(header, '').replace(footer, '') for page in pages]
    if not pages or not all(content):
        problems.append('empty pages')
    if not all(header in page and footer in page for page in pages):
        problems.append('missing header/footer')
    if len(pages) != 4:
        problems.append('unexpected pagination')
    if missing:
        problems.append('missing text')
    if not doc.inline_shapes or sum(images) < len(doc.inline_shapes) or not images[-1]:
        problems.append('missing image')
    if not doc.tables or not pages or any(_clean(cell.text) not in pages[-1]
                                          for table in doc.tables for cell in table._cells):
        problems.append('missing table text')
    return dict(file=source.stem, sha256=digest, pages=len(pages), chars=[len(p) for p in pages],
                images=images, expected_images=len(doc.inline_shapes), paragraphs=len(paragraphs),
                headings=sum(v > 0 for v in labels.values()), missing=missing,
                missing_headings=[key for key in missing if labels[key] > 0], problems=problems)


def _sheets(engine, pairs, reports):
    columns = max(1, max(r['pages'] for r in reports))
    width, height = 235, 312
    for start in range(0, len(pairs), 6):
        group = pairs[start:start + 6]
        with pdf.open() as sheet:
            canvas = sheet.new_page(width=columns * width, height=len(group) * height)
            for row, (source, target) in enumerate(group):
                with pdf.open(target) as rendered:
                    for index in range(len(rendered)):
                        left, top = width * index, height * row
                        bar = pdf.Rect(left, top, left + width, top + 18)
                        color = (.12, .27, .43) if row % 2 == 0 else (.06, .38, .32)
                        canvas.draw_rect(bar, color=None, fill=color)
                        label = f'{engine}   {source.stem}    p.{index + 1}'
                        canvas.insert_text((left + 8, top + 12), label, fontsize=9, color=(1, 1, 1))
                        slot = pdf.Rect(left, top + 18, left + width, top + height)
                        canvas.show_pdf_page(slot, rendered, index)
            path = EVIDENCE / f'{engine}-{1 + start // 6}.jpg'
            canvas.get_pixmap().save(path, jpg_quality=84)


def run(engine, samples, temp, soffice):
    target = temp / engine
    target.mkdir()
    pairs = [(path, target / (path.stem + '.pdf')) for path, _, _ in samples]
    if engine == 'word':
        version = render_word(pairs)
    else:
        version = render_libreoffice(soffice, pairs, temp)
    return assess(engine, samples, pairs, version)


def assess(engine, samples, pairs, version):
    reports = []
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    for (source, digest, labels), (_, output) in zip(samples, pairs):
        with pdf.open(output) as rendered:
            reports.append(inspect(source, digest, labels, rendered))
    _sheets(engine, pairs, reports)
    result = dict(engine=engine, version=version, files=reports)
    (EVIDENCE / (engine + '.json')).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    failed = [r['file'] for r in reports if r['problems']]
    print(engine, version, 'pages', sum(r['pages'] for r in reports), 'failed', failed)
    return not failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', choices=('word', 'libreoffice', 'both'), default='both')
    parser.add_argument('--soffice', type=Path)
    parser.add_argument('--outputs', type=Path, default=TMP / 'render-output')
    args = parser.parse_args()
    if args.engine != 'word' and not args.soffice:
        parser.error('--soffice is required for LibreOffice checks')
    temp = Path(mkdtemp(dir=TMP, prefix='render-'))
    print(temp, flush=True)
    samples = _stage(args.outputs, temp)
    engines = ('word', 'libreoffice') if args.engine == 'both' else (args.engine,)
    results = [run(engine, samples, temp, args.soffice) for engine in engines]
    if not all(results):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
