"""Compare the configuration with what Proxmox and the host report; list the steps."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field

from .budget import check_budget
from .config import VOLUMES, Config, Workstation
from .network import describe_slots, network_changes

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


SPICE_AUDIO = 'device=ich9-intel-hda,driver=spice'


def venus_args(hostmem_mib: int, screens: int) -> str:
    args = ('-display egl-headless,gl=core -device virtio-vga-gl,id=vga,bus=pcie.0,addr=0x1,'
            f'blob=on,hostmem={hostmem_mib}M,venus=on')
    return args + (f',max_outputs={screens}' if screens > 1 else '')


def spice_args(vmid: int, profile: str, hostmem_mib: int, screens: int, resolution: str, render_node: str) -> str:
    """The GPU console exported on a local SPICE socket with GL, for the host's own display (mode direct)."""
    width, height = resolution.split('x')
    device = 'virtio-vga-gl,id=vga,bus=pcie.0,addr=0x1'
    if profile == 'venus':
        device += f',blob=on,hostmem={hostmem_mib}M,venus=on'
    device += f',xres={width},yres={height}' + (f',max_outputs={screens}' if screens > 1 else '')
    return (f'-device {device} -spice unix=on,addr=/run/workstation/spice-{vmid}.sock,disable-ticketing=on,'
            f'gl=on,rendernode={render_node}')


def display_of(cfg: Config, ws: Workstation) -> tuple[str, str | None]:
    """('spice', resolution) when the host shows this workstation directly, else ('headless', None)."""
    d = cfg.host_display
    if d is not None and d.workstation == ws.name and d.mode == 'direct':
        return 'spice', d.resolution
    return 'headless', None


def gpu_matches(ws: Workstation, conf: dict, guarded: bool, display: str = 'headless', resolution: str | None = None,
                render_node: str = '/dev/dri/renderD128') -> bool:
    if guarded and conf.get('hookscript') != HOOKSCRIPT:
        return False
    if display == 'spice':
        return (conf.get('vga') == 'none' and conf.get('audio0') == SPICE_AUDIO and conf.get('args') ==
                spice_args(ws.vmid, ws.gpu.profile, ws.gpu.hostmem_mib, ws.screens, resolution, render_node))
    if ws.gpu.profile == 'venus':
        return conf.get('vga') == 'none' and conf.get('args') == venus_args(ws.gpu.hostmem_mib, ws.screens)
    if not guarded:
        return conf.get('vga') == virgl_vga(ws.screens)  # 'args' is root@pam's; an API token cannot clear it
    return conf.get('vga') == virgl_vga(ws.screens) and not conf.get('args')


def virgl_vga(screens: int) -> str:
    return 'virtio-gl,memory=256' + (f',max_outputs={screens}' if screens > 1 else '')


def wanted_resources(ws: Workstation) -> dict:
    out = {'cores': ws.cores, 'memory': ws.memory_mib}
    if ws.memory_min_mib is not None:
        out['balloon'] = ws.memory_min_mib
    if ws.reserved_cores is not None:
        out['cpuunits'] = 1000 * ws.reserved_cores
    return out


def resources_match(ws: Workstation, conf: dict) -> bool:
    return all(str(conf.get(k)) == str(v) for k, v in wanted_resources(ws).items())


def usb_devices(conf: dict) -> list[str]:
    """The host USB devices (VID:PID) set on a VM, in slot order."""
    out = []
    for i in range(4):
        m = re.match(r'host=([0-9a-fA-F]{4}:[0-9a-fA-F]{4})', conf.get(f'usb{i}', ''))
        if m:
            out.append(m.group(1).lower())
    return out


def disk_gib(value: str) -> int | None:
    """The size in GiB Proxmox reports for a disk line like 'local-lvm:vm-9-disk-1,serial=X,size=200G'."""
    m = re.search(r'(?:^|,)size=([0-9]+)([MGT])(?:,|$)', value)
    if m is None:
        return None
    return {'M': lambda n: n // 1024, 'G': lambda n: n, 'T': lambda n: n * 1024}[m.group(2)](int(m.group(1)))


def has_serial(value: str, serial: str) -> bool:
    return f'serial={serial}' in value.split(',')


def unused_disks(conf: dict) -> list[str]:
    """The disks a VM holds without using them ("unused0: <volume>"): detached, with their data."""
    return [f'{k}: {v}' for k, v in sorted(conf.items()) if re.fullmatch(r'unused[0-9]+', k)]


def volume_steps(ws: Workstation, conf: dict, pve, problems: list[str]) -> list[Step]:
    """Attach, grow or report the data volumes. Volumes are never detached or shrunk by a plan."""
    steps: list[Step] = []
    holder: dict | None = None  # the holder VM's config, {} when there is none or it is not ours
    for name, gib in ws.volumes.items():
        slot, serial, _ = VOLUMES[name]
        current = conf.get(slot)
        source, have = None, None
        if current:
            if not has_serial(current, serial):
                problems.append(f'{ws.name}: {slot} is not the {name} volume (serial {serial}); it is left alone')
                continue
            have = disk_gib(current)
        else:
            if holder is None:
                holder = {}
                if pve.vm(ws.holder_vmid) is not None:
                    found = pve.vm_config(ws.holder_vmid)
                    if 'workstation-data' in _tags(found):
                        holder = found
                    else:
                        problems.append(f'{ws.name}: VM {ws.holder_vmid} exists but is not the volume holder '
                                        f'(tag workstation-data); the volumes cannot be restored')
                        return steps
            held = holder.get(slot)
            if held and not has_serial(held, serial):
                problems.append(f'{ws.name}: the holder VM {ws.holder_vmid} has a different disk in {slot}')
                continue
            source = 'holder' if held else 'new'
            detached = [(ws.vmid, d) for d in unused_disks(conf)] + [(ws.holder_vmid, d) for d in unused_disks(holder)]
            if source == 'new' and detached:
                vmid = detached[0][0]
                problems.append(f'{ws.name}: the {name} volume is not attached, and VM {vmid} has detached disks '
                                f'({"; ".join(d for _, d in detached)}). No new empty disk is made beside them. If one of '
                                f'them is this volume, attach it again on the Proxmox host: qm set {vmid} --{slot} '
                                f'<volume>,serial={serial}. If none is, remove them from the VM in Proxmox.')
                continue
            have = disk_gib(held) if held else None
        if source is not None:
            steps.append(Step('attach_volume', ws.name, {'vmid': ws.vmid, 'volume': name, 'slot': slot, 'serial': serial,
                                                         'size_gib': gib, 'source': source, 'holder': ws.holder_vmid}))
        if have is not None and have < gib:
            steps.append(Step('resize_volume', ws.name, {'vmid': ws.vmid, 'volume': name, 'slot': slot, 'size_gib': gib,
                                                         'from_gib': have}))
        elif have is not None and have > gib:
            problems.append(f'{ws.name}: the {name} volume is {have} GiB, configured {gib} GiB; volumes are never shrunk')
    return steps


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
    facts = host_facts(cfg, pve, host)
    render_node = facts.get('render_node') or '/dev/dri/renderD128'
    for ws in cfg.workstations:
        status = pve.vm(ws.vmid)
        display, resolution = display_of(cfg, ws)
        gpu_detail = {'vmid': ws.vmid, 'profile': ws.gpu.profile, 'hostmem_mib': ws.gpu.hostmem_mib,
                      'screens': ws.screens, 'display': display, 'resolution': resolution}
        if status is None:
            observed['workstations'][ws.name] = 'missing'
            create = {'vmid': ws.vmid, 'cores': ws.cores, 'memory_mib': ws.memory_mib, 'disk_gib': ws.disk_gib}
            if ws.reserved_cores is not None:
                create['reserved_cores'] = ws.reserved_cores
            if ws.memory_min_mib is not None:
                create['memory_min_mib'] = ws.memory_min_mib
            steps.append(Step('create_vm', ws.name, create))
            if guarded:
                steps.append(Step('set_gpu', ws.name, {**gpu_detail, 'restart': False}))
            if ws.usb.host_devices:
                steps.append(Step('set_usb', ws.name, {'vmid': ws.vmid, 'devices': ws.usb.host_devices}))
            steps += volume_steps(ws, {}, pve, problems)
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
            if not resources_match(ws, conf):
                steps.append(Step('set_resources', ws.name, {'vmid': ws.vmid, 'options': wanted_resources(ws),
                                                             'running': running}))
            if not gpu_matches(ws, conf, guarded, display, resolution, render_node):
                if ws.gpu.profile == 'venus' and not guarded:
                    problems.append(f'{ws.name}: the venus profile needs the host channel')
                    continue
                steps.append(Step('set_gpu', ws.name, {**gpu_detail, 'restart': running}))
            if usb_devices(conf) != ws.usb.host_devices and (ws.usb.host_devices or usb_devices(conf)):
                steps.append(Step('set_usb', ws.name, {'vmid': ws.vmid, 'devices': ws.usb.host_devices}))
            steps += volume_steps(ws, conf, pve, problems)
            # cloud-init takes changed data for a new VM; the guest must know to keep its host keys first
            unkept = str(conf.get('ciupgrade', 1)) != '0'
            if unkept and running:
                steps.append(Step('keep_identity', ws.name, {'vmid': ws.vmid, 'running': True}))
            net = network_changes(ws, conf)
            if net is not None:
                # cloud-init reads the interfaces at boot, so a running VM is restarted.
                steps.append(Step('set_network', ws.name, {'vmid': ws.vmid, **net, 'restart': running,
                                                           **({'new_host_keys': True} if unkept and not running else {})}))
            if not running:
                steps.append(Step('start_vm', ws.name, {'vmid': ws.vmid}))
                starting.append(ws)
        steps.append(Step('provision', ws.name, {'address': ws.address, 'users': [u.name for u in ws.users]}))
        # otherwise only now: the guest has its part, and a new VM's first start has brought the image up to date
        if status is None or (unkept and not running):
            steps.append(Step('keep_identity', ws.name, {'vmid': ws.vmid, 'running': False}))
    if host is not None and not facts.get('prepared'):
        steps.insert(0, Step('prepare_host', 'host', {}))
    problems += check_budget(facts, starting, cfg.gtt_margin_mib, cfg.mem_margin_mib)
    if host is not None:
        kiosk = host.kiosk_status()
        observed['kiosk'] = kiosk
        d = cfg.host_display
        if d is not None:
            target = cfg.workstation(d.workstation)
            address = target.address
            wanted = {'address': address, 'connectors': d.connectors, 'resolution': d.resolution, 'fps': d.fps}
            current = {k: kiosk.get(k) for k in wanted}
            if d.mode == 'direct':
                wanted.update(mode='direct', vmid=target.vmid)
                current.update(mode=kiosk.get('mode'), vmid=kiosk.get('vmid'))
            elif kiosk.get('mode', 'stream') != 'stream':
                current['mode'] = kiosk.get('mode')  # differs from wanted: set again
            recreated = observed['workstations'].get(d.workstation) == 'missing'
            if not kiosk.get('active') or current != wanted or recreated:
                # A new VM has a new Sunshine certificate, so the kiosk pairs again (stream mode only).
                if d.mode == 'stream' and (not kiosk.get('active') or kiosk.get('address') != address or recreated
                                           or kiosk.get('mode', 'stream') != 'stream'):
                    steps.append(Step('kiosk_pair', 'host', {'address': address, 'workstation': d.workstation}))
                steps.append(Step('kiosk_set', 'host', wanted))
        elif kiosk.get('active') and (kiosk.get('address') in {ws.address for ws in cfg.workstations}
                                      or kiosk.get('vmid') in {ws.vmid for ws in cfg.workstations}):
            # Only a kiosk showing one of these workstations: another configuration may own the display.
            steps.append(Step('kiosk_off', 'host', {}))
    return Plan(steps, problems, observed)


def _sessions_ended(d: dict) -> str:
    if 'unpredictable' in d:
        return f' (whether it ends a session cannot be predicted ({d["unpredictable"]}))'
    if 'ends' not in d:
        return ''
    said = {'lightdm.service': 'ends the session at the screen',
            'workstation-gate.service': 'drops browser connections for a moment',
            'systemd-networkd.service': 'interrupts the network for a moment'}
    what = [said.get(u) or f'ends the browser desktop of {u.split("@", 1)[1].removesuffix(".service")}'
            for u in d['ends']]
    return f' ({", ".join(what) or "ends no running session"})'


def describe(step: Step) -> str:
    d = step.detail
    return {
        'prepare_host': lambda: 'prepare the host: GPU packages, Moonlight, kiosk user, GPU guard',
        'create_vm': lambda: f'create VM {d.get("vmid")} ({d.get("cores")} cores'
                             + (f', {d["reserved_cores"]} of them reserved' if d.get('reserved_cores') else '')
                             + f', {d.get("memory_mib")} MiB'
                             + (f', at least {d["memory_min_mib"]} MiB' if d.get('memory_min_mib') else '')
                             + f', {d.get("disk_gib")} GiB disk)',
        'set_resources': lambda: 'set ' + ', '.join(f'{k} {v}' for k, v in d.get('options', {}).items())
                                 + (' (memory takes effect at the next start)' if d.get('running') else ''),
        'set_usb': lambda: ('pass host USB devices ' + ', '.join(d['devices'])) if d.get('devices')
                           else 'remove the host USB devices',
        'set_gpu': lambda: f'set GPU profile {d.get("profile")}'
                           + (f' with {d.get("hostmem_mib")} MiB GPU memory' if d.get('profile') == 'venus' else '')
                           + (f', shown directly on the host at {d.get("resolution")}' if d.get('display') == 'spice' else '')
                           + (' (takes effect at the next start; the VM is restarted, which ends every session)' if d.get('restart') else ''),
        'set_network': lambda: describe_slots(d.get('slots', [])) + '; cloud-init applies it at the next start'
                               + (' (the VM is restarted, which ends every session)' if d.get('restart') else ''),
        'attach_volume': lambda: (f'attach the {d.get("volume")} volume ({d.get("size_gib")} GiB, {d.get("slot")}) '
                                  + ('kept from before' if d.get('source') == 'holder' else 'as a new disk')),
        'resize_volume': lambda: f'grow the {d.get("volume")} volume from {d.get("from_gib")} to {d.get("size_gib")} GiB',
        'start_vm': lambda: f'start VM {d.get("vmid")}',
        'keep_identity': lambda: 'a later network change keeps its SSH host keys and upgrades no packages',
        'provision': lambda: f'set up the guest at {d.get("address")} for {", ".join(d.get("users", []))}'
                             + _sessions_ended(d),
        'kiosk_pair': lambda: f'pair the host kiosk with {d.get("workstation")} ({d.get("address")})',
        'kiosk_set': lambda: f'show {d.get("address")} on {", ".join(d.get("connectors", []))} '
                             f'at {d.get("resolution")}@{d.get("fps")}'
                             + (' directly (SPICE GL)' if d.get('mode') == 'direct' else ' (Moonlight)'),
        'kiosk_off': lambda: 'turn the host kiosk off and give the displays back to the host console',
    }.get(step.kind, lambda: step.kind)()


def render(plan: Plan, fmt: str) -> str:
    if fmt == 'json':
        return json.dumps({'steps': [asdict(s) for s in plan.steps], 'problems': plan.problems,
                           'observed': plan.observed}, sort_keys=True)
    lines = [f'{s.target}: {describe(s)}' for s in plan.steps] or ['nothing to do']
    lines += [f'problem: {p}' for p in plan.problems]
    return '\n'.join(lines)
