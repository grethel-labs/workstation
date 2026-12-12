"""Command line: ./bin/service OPERATION --config PATH [--format human|json]."""
from __future__ import annotations

import argparse
import json
import sys

from .config import ConfigError, load_config

NAME = 'workstation'
OPERATIONS = ('validate', 'plan', 'apply', 'status', 'health', 'backup', 'restore', 'upgrade', 'destroy')

OK, FAILED, INVALID, NOT_IMPLEMENTED, UNSUPPORTED = 0, 1, 2, 3, 4


def emit(result: dict, fmt: str) -> None:
    if fmt == 'json':
        print(json.dumps(result, sort_keys=True))
    else:
        line = f"{result['operation']}: {result['result']}"
        if 'error' in result:
            line += f" - {result['error']}"
        print(line)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='service')
    parser.add_argument('operation', choices=OPERATIONS)
    parser.add_argument('--config', required=True)
    parser.add_argument('--format', choices=('human', 'json'), default='human')
    args = parser.parse_args(argv)
    base = {'operation': args.operation, 'service': NAME}
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        emit({**base, 'result': 'invalid_config', 'error': str(exc)}, args.format)
        return INVALID
    if args.operation == 'validate':
        emit({**base, 'result': 'valid', 'workstations': len(cfg.workstations)}, args.format)
        return OK
    emit({**base, 'result': 'not_implemented'}, args.format)
    return NOT_IMPLEMENTED


if __name__ == '__main__':
    sys.exit(main())
