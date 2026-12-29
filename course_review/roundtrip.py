"""Check the complete deterministic repair cycle on the frozen, unreviewed fixtures."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .holdout import check, is_word_owner_file
from .workflow import review


ROOT = Path(__file__).resolve().parent


def run(destination):
    folder = ROOT / 'holdout'
    check(folder)
    if destination.exists():
        raise FileExistsError('请指定尚不存在的结果目录')
    destination.parent.mkdir(parents=True, exist_ok=True)
    records = []
    with TemporaryDirectory(dir=destination.parent) as tmp:
        batch = Path(tmp) / 'render-output'
        batch.mkdir()
        for path in sorted((folder / 'data').glob('*.docx')):
            if is_word_owner_file(path):
                continue
            audit, repaired = review(path.read_bytes())
            if not repaired:
                raise ValueError(f'{path.name} 第一次修复未通过 {audit["errors"]}')
            second, repeated = review(repaired)
            if not second['ok'] or repaired != repeated:
                raise ValueError(f'{path.name} 修复稿复审失败或字节发生变化')
            (batch / path.name).write_bytes(repaired)
            records.append(dict(file=path.name, input_sha256=audit['input_sha256'],
                                output_sha256=audit['output_sha256'], gates=audit['gates'],
                                counts=audit['evidence']['actual_counts'], second_pass=True, identical=True))
        (batch / 'roundtrip.json').write_text(json.dumps(records, indent=2), encoding='utf-8')
        batch.rename(destination)
    print(f'{len(records)} 份报告两次修复一致，输出目录 {destination}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    run(parser.parse_args().destination)
