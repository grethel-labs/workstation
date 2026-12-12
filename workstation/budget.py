"""GPU memory (GTT) and host memory budget for workstations about to start."""
from __future__ import annotations

from .config import Workstation


def check_budget(facts: dict, starting: list[Workstation], gtt_margin_mib: int, mem_margin_mib: int) -> list[str]:
    """Return one message per problem; an empty list means everything fits."""
    problems = []
    hostmem = sum(w.gpu.hostmem_mib for w in starting)
    if hostmem:
        total, used = facts.get('gtt_total_mib'), facts.get('gtt_used_mib')
        names = ', '.join(w.name for w in starting if w.gpu.hostmem_mib)
        if total is None or used is None:
            problems.append(f'{names}: the host reports no GPU with GTT memory; the venus profile needs one')
        else:
            free = total - used
            if hostmem + gtt_margin_mib > free:
                problems.append(f'{names}: GPU memory (GTT) needs {hostmem} MiB plus a margin of {gtt_margin_mib} MiB, '
                                f'but only {free} MiB of {total} MiB are free')
    memory = sum(w.memory_mib for w in starting) + hostmem
    available = facts.get('mem_available_mib')
    if starting and available is not None and memory + mem_margin_mib > available:
        problems.append(f'{", ".join(w.name for w in starting)}: host memory needs {memory} MiB plus a margin of '
                        f'{mem_margin_mib} MiB, but only {available} MiB are available')
    return problems
