"""从六项心愿 JSON 生成只读日常计划。"""
import argparse
import json
from pathlib import Path

from tasks.daily_plan import describe_plan, plan_daily


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path, help='心愿文件，例如 examples/daily_wishes.json')
    parser.add_argument('--json', action='store_true', help='输出结构化计划')
    args = parser.parse_args(argv)
    try:
        report = plan_daily(json.loads(args.file.read_text(encoding='utf-8-sig')))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else describe_plan(report))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
