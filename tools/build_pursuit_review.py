"""Build a local review page from the three independent pursuit reports."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build():
    root = ROOT / 'cache/pursuit'
    demos = []
    for i, name in enumerate(('mountain-independent', 'BV1EA4kzvE3A_p2', 'BV1EA4kzvE3A_p3'), 1):
        report = json.loads((root / f'area-{i}-2.json').read_text('utf8'))
        report['src'] = name + '.mp4'
        demos.append(report)
    page = (ROOT / 'routes/pursuit_review.html').read_text('utf8')
    data = json.dumps(demos, ensure_ascii=False, separators=(',', ':')).replace('<', r'\u003c')
    page = page.replace('/*DATA*/[]', data).replace('href="starlight_pursuit.html"', 'href="../../routes/starlight_pursuit.html"')
    (root / 'review.html').write_text(page, 'utf8')


if __name__ == '__main__':
    build()
