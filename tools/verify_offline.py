"""在新目录内重建四段离线回放和一段漏拾反例，逐段核对结果并保留 JSON 日志。"""

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.cli_encoding import configure_utf8_streams
from examples.build_flows import make
from start_flow import main as run_flow


def verify(root):
    root.mkdir(parents=True, exist_ok=False)
    cases = {
        'route': {},
        'daily': {'daily': True},
        'pursuit': {'pursuit': True},
        'valley': {'valley': True},
    }
    summary = {}
    for name, options in cases.items():
        make(root / name, **options)
    missed = root / 'missed'
    shutil.copytree(root / 'valley', missed)
    frames = sorted((missed / 'frames').glob('*.png'))
    for i in range(65):
        shutil.copyfile(frames[-3], missed / 'frames' / f'{i + len(frames) - 2:03d}.png')
    for name in [*cases, 'missed']:
        folder = root / name
        report = folder / 'result.json'
        rc = run_flow(
            [str(folder / 'profile.json'), '--replay', str(folder / 'frames'), '--report', str(report)]
        )
        data = json.loads(report.read_text(encoding='utf8'))
        expected = name != 'missed'
        ok = (
            (rc == 0 and data['passed'])
            if expected
            else (rc == 2 and not data['passed'] and '拾取和追寻完成' in data.get('error', ''))
        )
        summary[name] = {
            'as_expected': ok,
            'frames': data['frames'],
            'inputs': len(data['inputs']),
            'expected_success': expected,
        }
    (root / 'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf8')
    return all(s['as_expected'] for s in summary.values())


if __name__ == '__main__':
    configure_utf8_streams()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    raise SystemExit(0 if verify(parser.parse_args().output) else 1)
