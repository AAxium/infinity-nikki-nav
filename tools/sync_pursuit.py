"""把审核过的路线与套装资料嵌入独立 HTML 手册。"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'routes'


def render(html, knowledge):
    data = json.dumps(knowledge, ensure_ascii=False, separators=(',', ':')).replace('<', r'\u003c')
    return (
        html.split('// BEGIN KNOWLEDGE')[0]
        + '// BEGIN KNOWLEDGE\nconst knowledge='
        + data
        + ';\n// END KNOWLEDGE'
        + html.split('// END KNOWLEDGE')[1]
    )


if __name__ == '__main__':
    path = ROOT / 'starlight_pursuit.html'
    path.write_text(
        render(
            path.read_text(encoding='utf8'), json.loads((ROOT / 'pursuit.json').read_text(encoding='utf8'))
        ),
        encoding='utf8',
    )
