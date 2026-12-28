"""Quiet the guest's writing for a snapshot: the freeze lasts as long as writing out what is still in memory
(design 9.1). `prepare` lowers the limit and syncs; `restore` puts the old values back, and a timer does so too
if the run that called dies."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

LOW = {'dirty_bytes': 64 << 20, 'dirty_background_bytes': 16 << 20}
PAIRS = (('dirty_bytes', 'dirty_ratio'), ('dirty_background_bytes', 'dirty_background_ratio'))
UNIT = 'ws-quiesce-restore'
STATE = Path('/run/ws-quiesce.json')


def _call(command: list[str]) -> None:
    subprocess.run(command, check=False, capture_output=True)


def main(action: str, vm: Path = Path('/proc/sys/vm'), state: Path = STATE, call=_call) -> None:
    if action == 'prepare':
        if not state.exists():  # keep the values from before the first call
            state.write_text(json.dumps({name: int((vm / name).read_text()) for pair in PAIRS for name in pair}))
        call(['systemctl', 'stop', f'{UNIT}.timer'])
        call(['systemd-run', f'--unit={UNIT}', '--on-active=900', '--collect', sys.executable, '-B',
              str(Path(__file__).resolve()), 'restore'])
        for name, value in LOW.items():
            (vm / name).write_text(f'{value}\n')
        call(['sync'])
    elif action == 'restore':
        if not state.exists():
            return
        old = json.loads(state.read_text())
        for by_bytes, by_ratio in PAIRS:  # setting one of a pair clears the other
            name = by_bytes if old[by_bytes] else by_ratio
            (vm / name).write_text(f'{old[name]}\n')
        state.unlink()
        call(['systemctl', 'stop', f'{UNIT}.timer'])
    else:
        raise SystemExit('expected prepare or restore')


if __name__ == '__main__':
    main(sys.argv[1])
    print(json.dumps({'ok': True}))
