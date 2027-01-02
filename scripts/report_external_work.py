"""Report external work using the existing AoiTalk plugin authentication."""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'plugins' / 'AoiTalk_Plugin'))
from aoitalk_plugin.external_work import aoitalk_external_work_report


def main():
    parser = argparse.ArgumentParser(description='Report or link work in an already registered AoiTalk repository.')
    sub = parser.add_subparsers(dest='action', required=True)
    for action in ('report', 'link'):
        p = sub.add_parser(action)
        repo = p.add_mutually_exclusive_group(required=True)
        repo.add_argument('--repo-id', dest='repository_id')
        repo.add_argument('--repo-path', dest='registered_path')
        p.add_argument('--task-id')
        if action == 'report':
            p.add_argument('--branch', required=True)
            p.add_argument('--worktree')
            p.add_argument('--agent')
            p.add_argument('--state', choices=('working', 'implemented', 'awaiting_integration'), default='working')
            p.add_argument('--summary')
            p.add_argument('--reviewed-sha')
            p.add_argument('--verification')
        else:
            p.add_argument('--work-id', required=True)
    args = vars(parser.parse_args()); args.pop('action')
    result = asyncio.run(aoitalk_external_work_report(**args))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get('ok') else 1

if __name__ == '__main__':
    sys.exit(main())
