"""Carry out a plan, and report status and health."""
from __future__ import annotations

import secrets
import time
from dataclasses import replace

from .config import TIMEZONE_RE, Config, ConfigError, Workstation
from .proxmox import PveError
from .ssh import RemoteError
from .plan import Plan, Step, make_plan, virgl_vga


class ApplyError(RuntimeError):
    pass


def refresh_bookmarks(cfg, ws, guest) -> dict:
    """Fill the dynamic bookmark folders once after provisioning; a failure is reported, not fatal."""
    from .config import chrome_sources
    from .opstend import apps_list
    names = sorted({s for a in ws.apps for s in chrome_sources(a)})
    out = {}
    for name in names:
        try:
            out[name] = guest.set_dynamic(name, apps_list(cfg.bookmark_sources[name]))
        except (ConfigError, RemoteError) as exc:
            out[name] = {'error': str(exc)}
    return out


def scoped(cfg: Config, only: str | None) -> tuple[Config, bool]:
    """Limit the configuration to one workstation; return it and whether the kiosk is in scope."""
    if only is None:
        return cfg, True
    ws = cfg.workstation(only)  # KeyError for an unknown name
    display = cfg.host_display if cfg.host_display and cfg.host_display.workstation == only else None
    return replace(cfg, workstations=[ws], host_display=display), display is not None


def host_timezone(cfg: Config, pve) -> str | None:
    """The configured time zone, else the Proxmox node's (the guests show the time where the host is)."""
    if cfg.defaults.timezone:
        return cfg.defaults.timezone
    try:
        tz = (pve.get(f'/nodes/{cfg.proxmox.node}/time') or {}).get('timezone')
    except PveError:
        return None
    return tz if isinstance(tz, str) and TIMEZONE_RE.fullmatch(tz) else None


def plan_for(cfg: Config, pve, host, kiosk_in_scope: bool) -> Plan:
    plan = make_plan(cfg, pve, host)
    if not kiosk_in_scope:
        plan.steps = [s for s in plan.steps if not s.kind.startswith('kiosk_')]  # host preparation stays
    return plan


def browser_entries(ws: Workstation, sessions) -> list[dict]:
    out = []
    for s in sessions:
        # the mirror of the console keeps the console's size; the browser scales it
        url = f'https://{ws.address}:{s["port"]}/' + ('?resize=scale' if s.get('mirror') else '')
        out.append({'user': s['user'], 'url': url, 'fingerprint': s.get('fingerprint'),
                    **({'mirror': True} if s.get('mirror') else {}), **({'ok': s['ok']} if 'ok' in s else {})})
    return out


def apply(cfg: Config, plan: Plan, pve, host, guest_factory, pair_timeout: float = 180) -> dict:
    if plan.problems:
        raise ApplyError('; '.join(plan.problems))
    done, results = [], {}
    for step in plan.steps:
        _run_step(cfg, step, pve, host, guest_factory, results, pair_timeout)
        done.append(step.kind + ':' + step.target)
    return {'steps': done, 'workstations': results}


def _run_step(cfg: Config, step: Step, pve, host, guest_factory, results: dict, pair_timeout: float) -> None:
    d = step.detail
    if step.kind == 'prepare_host':
        host.prepare()
    elif step.kind == 'create_vm':
        ws = cfg.workstation(step.target)
        pve.create_vm(ws, cfg.defaults, cfg.provisioning)
        guest_factory(ws).forget_host_key()  # a new VM has a new host key; the old one would be refused
    elif step.kind == 'set_gpu':
        if d.get('restart'):
            pve.shutdown(d['vmid'])
        if host is None:  # virgl without the host channel: Proxmox's own vga option is enough
            pve.set_config(d['vmid'], vga=virgl_vga(d['screens']))
        elif d.get('display') == 'spice':
            host.gpu(d['vmid'], d['profile'], d['hostmem_mib'], d['screens'], 'spice', d['resolution'])
        else:
            host.gpu(d['vmid'], d['profile'], d['hostmem_mib'], d['screens'])
        if d.get('restart'):
            pve.start(d['vmid'])
    elif step.kind == 'set_resources':
        pve.set_config(d['vmid'], **d['options'])
    elif step.kind == 'set_network':
        if d.get('restart'):
            pve.shutdown(d['vmid'])
        pve.set_config(d['vmid'], **d['options'], **({'delete': ','.join(d['delete'])} if d['delete'] else {}))
        if d.get('restart'):
            pve.start(d['vmid'])
        # Changed cloud-init data is a new instance for cloud-init, which then makes new SSH host keys.
        guest_factory(cfg.workstation(step.target)).forget_host_key()
    elif step.kind == 'set_usb':
        host.usb(d['vmid'], d['devices'])
    elif step.kind == 'start_vm':
        pve.start(d['vmid'])
    elif step.kind == 'provision':
        ws = cfg.workstation(step.target)
        guest = guest_factory(ws)
        guest.wait_ready()
        display = cfg.host_display
        resolution = display.resolution if display is not None and display.workstation == ws.name else '1920x1080'
        r = guest.provision(ws, cfg.provisioning, resolution, timezone=host_timezone(cfg, pve))
        results[ws.name] = {'browser': browser_entries(ws, r.get('kasm', [])), 'sunshine': r.get('sunshine'),
                            'renderer': r.get('renderer'), 'vulkan': r.get('vulkan')}
        results[ws.name]['bookmarks'] = refresh_bookmarks(cfg, ws, guest)
    elif step.kind == 'kiosk_pair':
        ws = cfg.workstation(d['workstation'])
        pin = f'{secrets.randbelow(10000):04d}'
        guest = guest_factory(ws)
        name = f'kiosk-{cfg.proxmox.node}'
        guest.sunshine_forget(name)  # Sunshine refuses a client certificate it holds twice
        host.kiosk_pair(ws.address, pin)
        guest.sunshine_accept(pin, name)
        deadline = time.monotonic() + pair_timeout
        while True:
            state = host.kiosk_pair_status(ws.address)
            if state == 'paired':
                break
            if state == 'failed' or time.monotonic() > deadline:
                raise ApplyError(f'kiosk pairing with {ws.name} did not finish ({state})')
            time.sleep(2)
    elif step.kind == 'kiosk_set':
        if d.get('mode') == 'direct':
            host.kiosk_set(d['address'], d['connectors'], d['resolution'], d['fps'], 'direct', d['vmid'])
        else:
            host.kiosk_set(d['address'], d['connectors'], d['resolution'], d['fps'])
    elif step.kind == 'kiosk_off':
        host.kiosk_off()
    else:
        raise ApplyError(f'unknown step {step.kind}')


def status(cfg: Config, pve, host, guest_factory, kiosk_in_scope: bool) -> dict:
    out = {'workstations': {}, 'kiosk': None}
    for ws in cfg.workstations:
        st = pve.vm(ws.vmid)
        entry = {'vm': st.get('status') if st else 'missing', 'profile': ws.gpu.profile, 'address': ws.address}
        if st and st.get('status') == 'running':
            try:
                h = guest_factory(ws).health()
            except Exception as exc:  # report, do not abort the overview
                entry['guest_error'] = str(exc)
            else:
                sessions = [{'user': u, 'port': v['port'], 'ok': v['ok'], 'fingerprint': h.get('fingerprint'),
                             'mirror': v.get('mirror', False)} for u, v in h.get('kasm', {}).items()]
                entry.update(renderer=h.get('renderer'), vulkan=h.get('vulkan'), sunshine=h.get('sunshine'),
                             console=h.get('console'), console_user=h.get('console_user'),
                             console_session=h.get('console_session'), browser=browser_entries(ws, sessions))
                if h.get('addresses'):
                    entry['addresses'] = h['addresses']
        out['workstations'][ws.name] = entry
    if host is not None and kiosk_in_scope:
        out['kiosk'] = host.kiosk_status()
    return out


def health_problems(cfg: Config, st: dict) -> list[str]:
    problems = []
    for ws in cfg.workstations:
        e = st['workstations'][ws.name]
        if e['vm'] != 'running':
            problems.append(f'{ws.name}: VM is {e["vm"]}')
            continue
        if 'guest_error' in e:
            problems.append(f'{ws.name}: guest not reachable: {e["guest_error"]}')
            continue
        if 'virgl' not in (e.get('renderer') or ''):
            problems.append(f'{ws.name}: OpenGL does not run on the virtual GPU ({e.get("renderer")})')
        if ws.gpu.profile == 'venus' and 'Venus' not in (e.get('vulkan') or ''):
            problems.append(f'{ws.name}: Vulkan does not run on Venus ({e.get("vulkan")})')
        for b in e.get('browser', []):
            if not b.get('ok'):
                problems.append(f'{ws.name}: browser session of {b["user"]} does not answer')
        if ws.stream.enabled and any(u.console for u in ws.users):
            if e.get('console_session') is False:
                problems.append(f'{ws.name}: console: no session')
            if e.get('sunshine') is not True:
                problems.append(f'{ws.name}: sunshine: down')
        if e.get('console') is False:
            problems.append(f'{ws.name}: the GPU console (LightDM) is not running')
    d = cfg.host_display
    k = st.get('kiosk')
    if d is not None and k is not None:
        if not k.get('active') or k.get('address') != cfg.workstation(d.workstation).address:
            problems.append(f'host kiosk does not show {d.workstation}')
    return problems


def destroy(cfg: Config, pve, host, kiosk_in_scope: bool) -> list[str]:
    destroyed = []
    for ws in cfg.workstations:
        st = pve.vm(ws.vmid)
        if st is None:
            continue
        tags = pve.vm_config(ws.vmid).get('tags', '')
        if 'workstation' not in tags.replace(';', ',').split(','):
            raise ApplyError(f'{ws.name}: VM {ws.vmid} is not tagged workstation; not destroyed')
        if host is not None:
            k = host.kiosk_status()
            if k.get('active') and k.get('address') == ws.address:
                host.kiosk_off()
        if st.get('status') == 'running':
            pve.shutdown(ws.vmid)
        pve.destroy(ws.vmid)
        destroyed.append(ws.name)
    return destroyed
