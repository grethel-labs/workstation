"""Compare the configuration with what Proxmox and the host report; list the steps."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field

from .budget import check_budget
from .config import Config, Workstation

HOOKSCRIPT = 'local:snippets/workstation-gpu-guard'


@dataclass
class Step:
    kind: str
    target: str
    detail: dict = field(default_factory=dict)


@dataclass
class Plan:
    steps: list[Step]
    problems: list[str]
    observed: dict


def venus_args(hostmem_mib: int, screens: int) -> str:
    args = ('-display egl-headless,gl=core -device virtio-vga-gl,id=vga,bus=pcie.0,addr=0x1,'
            f'blob=on,hostmem={hostmem_mib}M,venus=on')
    return args + (f',max_outputs={screens}' if screens > 1 else '')


def gpu_matches(ws: Workstation, conf: dict, guarded: bool) -> bool:
    if guarded and conf.get('hookscript') != HOOKSCRIPT:
        return False
    if ws.gpu.profile == 'venus':
        return conf.get('vga') == 'none' and conf.get('args') == venus_args(ws.gpu.hostmem_mib, ws.screens)
    if not guarded:
        return conf.get('vga') == virgl_vga(ws.screens)  # 'args' is root@pam's; an API token cannot clear it
    return conf.get('vga') == virgl_vga(ws.screens) and not conf.get('args')


def virgl_vga(screens: int) -> str:
    return 'virtio-gl,memory=256' + (f',max_outputs={screens}' if screens > 1 else '')


def _tags(conf: dict) -> list[str]:
    return [t for t in re.split(r'[;, ]+', conf.get('tags', '')) if t]


def host_facts(cfg: Config, pve, host) -> dict:
    if host is not None:
        return host.facts()
    status = pve.get(f'/nodes/{cfg.proxmox.node}/status') or {}
    mem = status.get('memory', {})
    available = mem.get('available', mem.get('free'))
    return {'gtt_total_mib': None, 'gtt_used_mib': None,
            'mem_available_mib': available // 1048576 if isinstance(available, int) else None}


def make_plan(cfg: Config, pve, host) -> Plan:
    steps: list[Step] = []
    problems: list[str] = []
    observed: dict = {'workstations': {}, 'kiosk': None}
    guarded = cfg.proxmox.host_channel is not None
    starting: list[Workstation] = []
    for ws in cfg.workstations:
        status = pve.vm(ws.vmid)
        if status is None:
            observed['workstations'][ws.name] = 'missing'
            steps.append(Step('create_vm', ws.name, {'vmid': ws.vmid, 'cores': ws.cores, 'memory_mib': ws.memory_mib,
                                                     'disk_gib': ws.disk_gib}))
            if guarded:
                steps.append(Step('set_gpu', ws.name, {'vmid': ws.vmid, 'profile': ws.gpu.profile,
                                                       'hostmem_mib': ws.gpu.hostmem_mib, 'screens': ws.screens,
                                                       'restart': False}))
            steps.append(Step('start_vm', ws.name, {'vmid': ws.vmid}))
            starting.append(ws)
        else:
            conf = pve.vm_config(ws.vmid)
            state = status.get('status', 'unknown')
            observed['workstations'][ws.name] = state
            if 'workstation' not in _tags(conf):
                problems.append(f'{ws.name}: VM {ws.vmid} exists but is not tagged workstation; it is left alone')
                continue
            running = state == 'running'
            if not gpu_matches(ws, conf, guarded):
                if ws.gpu.profile == 'venus' and not guarded:
                    problems.append(f'{ws.name}: the venus profile needs the host channel')
                    continue
                steps.append(Step('set_gpu', ws.name, {'vmid': ws.vmid, 'profile': ws.gpu.profile,
                                                       'hostmem_mib': ws.gpu.hostmem_mib, 'screens': ws.screens,
                                                       'restart': running}))
            if not running:
                steps.append(Step('start_vm', ws.name, {'vmid': ws.vmid}))
                starting.append(ws)
        steps.append(Step('provision', ws.name, {'address': ws.address, 'users': [u.name for u in ws.users]}))
    facts = host_facts(cfg, pve, host)
    if host is not None and not facts.get('prepared'):
        steps.insert(0, Step('prepare_host', 'host', {}))
    problems += check_budget(facts, starting, cfg.gtt_margin_mib, cfg.mem_margin_mib)
    if host is not None:
        kiosk = host.kiosk_status()
        observed['kiosk'] = kiosk
        d = cfg.host_display
        if d is not None:
            address = cfg.workstation(d.workstation).address
            wanted = {'address': address, 'connectors': d.connectors, 'resolution': d.resolution, 'fps': d.fps}
            current = {k: kiosk.get(k) for k in wanted}
            recreated = observed['workstations'].get(d.workstation) == 'missing'
            if not kiosk.get('active') or current != wanted or recreated:
                # A new VM has a new Sunshine certificate, so the kiosk pairs again.
                if not kiosk.get('active') or kiosk.get('address') != address or recreated:
                    steps.append(Step('kiosk_pair', 'host', {'address': address, 'workstation': d.workstation}))
                steps.append(Step('kiosk_set', 'host', wanted))
        elif kiosk.get('active'):
            steps.append(Step('kiosk_off', 'host', {}))
    return Plan(steps, problems, observed)


def describe(step: Step) -> str:
    d = step.detail
    return {
        'prepare_host': lambda: 'prepare the host: GPU packages, Moonlight, kiosk user, GPU guard',
        'create_vm': lambda: f'create VM {d.get("vmid")} ({d.get("cores")} cores, {d.get("memory_mib")} MiB, '
                             f'{d.get("disk_gib")} GiB disk)',
        'set_gpu': lambda: f'set GPU profile {d.get("profile")}'
                           + (f' with {d.get("hostmem_mib")} MiB GPU memory' if d.get('profile') == 'venus' else '')
                           + (' (takes effect at the next start; the VM is restarted)' if d.get('restart') else ''),
        'start_vm': lambda: f'start VM {d.get("vmid")}',
        'provision': lambda: f'set up the guest at {d.get("address")} for {", ".join(d.get("users", []))}',
        'kiosk_pair': lambda: f'pair the host kiosk with {d.get("workstation")} ({d.get("address")})',
        'kiosk_set': lambda: f'show {d.get("address")} on {", ".join(d.get("connectors", []))} '
                             f'at {d.get("resolution")}@{d.get("fps")}',
        'kiosk_off': lambda: 'turn the host kiosk off and give the displays back to the host console',
    }.get(step.kind, lambda: step.kind)()


def render(plan: Plan, fmt: str) -> str:
    if fmt == 'json':
        return json.dumps({'steps': [asdict(s) for s in plan.steps], 'problems': plan.problems,
                           'observed': plan.observed}, sort_keys=True)
    lines = [f'{s.target}: {describe(s)}' for s in plan.steps] or ['nothing to do']
    lines += [f'problem: {p}' for p in plan.problems]
    return '\n'.join(lines)
