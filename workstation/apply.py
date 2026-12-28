"""Carry out a plan, and report status and health."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import secrets
import time
from dataclasses import replace

from .config import TIMEZONE_RE, VOLUMES, Config, ConfigError, Workstation, displaced_characters
from . import backup, retention, schedule, snapshot
from .proxmox import PveError
from .ssh import RemoteError
from .plan import Plan, Step, make_plan, virgl_vga, _tags, unused_disks


class ApplyError(RuntimeError):
    pass


def _console_resolution(cfg: Config, ws: Workstation) -> str:
    display = cfg.host_display
    return display.resolution if display is not None and display.workstation == ws.name else '1920x1080'


def preview_sessions(cfg: Config, plan: Plan, pve, guest_factory) -> None:
    """Note at each setup step of a running workstation which sessions it would end, or that it cannot be told."""
    restarted = {s.target for s in plan.steps if s.detail.get('restart')}  # their steps already say it
    for step in plan.steps:
        if (step.kind != 'provision' or step.target in restarted
                or plan.observed['workstations'].get(step.target) != 'running'):
            continue
        ws = cfg.workstation(step.target)
        try:
            found = guest_factory(ws).preview(ws, cfg.provisioning, _console_resolution(cfg, ws),
                                              timezone=host_timezone(cfg, pve))
        except (RemoteError, PveError, ConfigError, OSError) as exc:
            found = {'unpredictable': str(exc)[:200]}
        step.detail.update({k: found[k] for k in ('ends', 'unpredictable') if k in found}
                           or {'unpredictable': 'the guest gave no answer to this'})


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
    elif step.kind == 'keep_identity':
        if d.get('running'):
            guest_factory(cfg.workstation(step.target)).keep_host_keys()
        pve.set_config(d['vmid'], ciupgrade=0)
    elif step.kind == 'set_network':
        if d.get('restart'):
            pve.shutdown(d['vmid'])
        pve.set_config(d['vmid'], **d['options'], **({'delete': ','.join(d['delete'])} if d['delete'] else {}))
        if d.get('restart'):
            pve.start(d['vmid'])
        # Changed cloud-init data is a new instance for cloud-init. Its host keys stay (keep_identity) unless the
        # guest never got to hear of that; only then is the trusted key dropped.
        if d.get('new_host_keys'):
            guest_factory(cfg.workstation(step.target)).forget_host_key()
    elif step.kind == 'attach_volume':
        if d['source'] == 'holder':
            pve.move_disk(d['holder'], d['slot'], d['vmid'], d['slot'])
        else:
            pve.set_config(d['vmid'], **{d['slot']: f'{cfg.defaults.storage}:{d["size_gib"]},serial={d["serial"]}'})
    elif step.kind == 'resize_volume':
        pve.resize_disk(d['vmid'], d['slot'], d['size_gib'])
    elif step.kind == 'set_usb':
        host.usb(d['vmid'], d['devices'])
    elif step.kind == 'start_vm':
        pve.start(d['vmid'])
    elif step.kind == 'provision':
        ws = cfg.workstation(step.target)
        guest = guest_factory(ws)
        guest.wait_ready()
        resolution = _console_resolution(cfg, ws)
        r = guest.provision(ws, cfg.provisioning, resolution, timezone=host_timezone(cfg, pve))
        results[ws.name] = {'browser': browser_entries(ws, r.get('kasm', [])), 'sunshine': r.get('sunshine'),
                            'renderer': r.get('renderer'), 'vulkan': r.get('vulkan'),
                            **({'volumes': r['volumes']} if r.get('volumes') else {}),
                            **({'workspace': r['workspace']} if r.get('workspace') else {}),
                            **{k: r[k] for k in ('library', 'library_note') if r.get(k)}}
        results[ws.name]['bookmarks'] = refresh_bookmarks(cfg, ws, guest)
        lost = displaced_characters(ws.browser.extra_characters)
        if lost and (ws.one_desktop or ws.browser.mirror_console):
            results[ws.name]['characters_without_key'] = lost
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


def status(cfg: Config, pve, host, guest_factory, kiosk_in_scope: bool, state=None) -> dict:
    out = {'workstations': {}, 'kiosk': None}
    for ws in cfg.workstations:
        st = pve.vm(ws.vmid)
        entry = {'vm': st.get('status') if st else 'missing', 'profile': ws.gpu.profile, 'address': ws.address}
        if st and ws.repository:
            left = snapshot.names(pve, ws.vmid)  # an unfinished one is listed too
            if left:
                entry['backup_snapshot'] = {'lock': st.get('lock'), 'left': left}
        if ws.repository and state is not None and (last := backup.last_run(state, ws.name)):
            entry['last_backup'] = last
        if ws.repository and state is not None and (last := backup.last_run(state, ws.name, 'restore')):
            entry['last_restore'] = last
        if ws.backup_schedule and state is not None and (noted := schedule.problems(ws, state)):
            entry['schedule_problems'] = noted
        if ws.repository and state is not None and (last := retention.last_check(state, ws)):
            entry['last_check'] = {k: v for k, v in last.items() if k != 'parts'}
        if st and st.get('status') == 'running':
            try:
                h = guest_factory(ws).health()
            except Exception as exc:  # report, do not abort the overview
                entry['guest_error'] = str(exc)
            else:
                sessions = [{'user': u, 'port': v['port'], 'ok': v['ok'], 'fingerprint': h.get('fingerprint'),
                             'mirror': v.get('mirror', False)} for u, v in h.get('kasm', {}).items()]
                if h.get('old_copies'):
                    entry['old_copies'] = h['old_copies']
                if h.get('volumes'):
                    entry['volumes'] = h['volumes']
                if h.get('restarts'):
                    entry['restarts'] = h['restarts']
                if h.get('egress'):
                    entry['egress'] = h['egress']
                entry.update(renderer=h.get('renderer'), vulkan=h.get('vulkan'), sunshine=h.get('sunshine'),
                             console=h.get('console'), console_user=h.get('console_user'),
                             console_session=h.get('console_session'), browser=browser_entries(ws, sessions))
                if h.get('addresses'):
                    entry['addresses'] = h['addresses']
        out['workstations'][ws.name] = entry
    if host is not None and kiosk_in_scope:
        try:
            out['kiosk'] = host.kiosk_status()
        except RemoteError as exc:  # for example a key that is limited to the verbs of backups
            out['kiosk'] = {'error': str(exc)}
    return out


def _utc() -> datetime:
    return datetime.now(timezone.utc)


def _waiting(name: str, restarts: dict) -> list[str]:
    """Restarts that wait: of a security update at once, of another once it has waited a day."""
    out = []
    for security in (True, False):
        units = [s['unit'] for s in restarts.get('services', []) if bool(s['security']) == security
                 and (security or _utc() - datetime.fromisoformat(s['since']) >= timedelta(days=1))]
        if units:
            what = 'a security update is not yet active: ' if security else 'an update '
            out.append(f'{name}: {what}{", ".join(units)} waits for a restart (restarts --now does it at once)')
    if restarts.get('reboot'):
        out.append(f'{name}: a new kernel waits for a reboot')
    return out


def health_problems(cfg: Config, st: dict) -> list[str]:
    problems = []
    for ws in cfg.workstations:
        e = st['workstations'][ws.name]
        problems += e.get('schedule_problems', [])
        last = e.get('last_backup') or {}
        since = f'; the last complete one is from {last["last_complete"]}' if last.get('last_complete') else ''
        if last.get('result') == 'failed':
            problems.append(f'{ws.name}: the last backup failed: {last.get("error")}{since}')
        elif last.get('result') == 'unfinished':
            problems.append(f'{ws.name}: the last backup did not finish (started {last.get("time")}){since}')
        elif last.get('result') == 'incomplete':
            problems.append(f'{ws.name}: the last backup is incomplete ({last.get("unreadable_count", 0)} files could '
                            f'not be read){since}')
        restored = e.get('last_restore') or {}
        if restored.get('result') == 'unfinished':
            problems.append(f'{ws.name}: the last restore did not finish; run it again, or restore --undo')
        elif restored.get('result') == 'failed':
            problems.append(f'{ws.name}: the last restore failed: {restored.get("error")}')
        if (e.get('last_check') or {}).get('damaged'):
            problems.append(f'{ws.name}: the backup repository is damaged: {e["last_check"].get("error")}')
        snap = e.get('backup_snapshot')
        if snap and str(snap['lock']).startswith('snapshot'):
            problems.append(f'{ws.name}: the VM is locked by a backup snapshot; unless a backup is running now, the '
                            f'next backup run releases it')
        elif snap and snap['left']:
            problems.append(f'{ws.name}: a backup snapshot was left behind (or a backup is running now); the next '
                            f'backup run removes it')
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
        for vol, mounted in (e.get('volumes') or {}).items():
            if not mounted:
                problems.append(f'{ws.name}: the {vol} volume is not mounted')
        problems += _waiting(ws.name, e.get('restarts') or {})
        if e.get('console') is False:
            problems.append(f'{ws.name}: the GPU console (LightDM) is not running')
        if ws.egress_blocked and any(not u.full_egress for u in ws.users):
            egress = e.get('egress') or {}
            if not egress.get('ok'):
                problems.append(f'{ws.name}: the egress block is missing or was changed (apply puts it back)')
            if egress.get('can_lift'):
                problems.append(f'{ws.name}: {", ".join(egress["can_lift"])}: with administrator rights the egress '
                                f'block can be lifted')
    d = cfg.host_display
    k = st.get('kiosk')
    if d is not None and k is not None:
        if not k.get('active') or k.get('address') != cfg.workstation(d.workstation).address:
            problems.append(f'host kiosk does not show {d.workstation}')
    return problems


def keep_volumes(cfg: Config, ws: Workstation, pve) -> list[str]:
    """Hand the data volumes of a stopped VM to its holder VM, so destroying the VM does not delete them."""
    conf = pve.vm_config(ws.vmid)
    present = [(n, VOLUMES[n][0]) for n in VOLUMES if VOLUMES[n][0] in conf and f'serial={VOLUMES[n][1]}' in conf[VOLUMES[n][0]].split(',')]
    if not present:
        return []
    if pve.vm(ws.holder_vmid) is None:
        pve.create_holder(ws.holder_vmid, f'{ws.name}-data')
    holder = pve.vm_config(ws.holder_vmid)
    if 'workstation-data' not in [t for t in holder.get('tags', '').replace(';', ',').split(',') if t]:
        raise ApplyError(f'{ws.name}: VM {ws.holder_vmid} is not a volume holder (tag workstation-data); nothing was destroyed')
    clash = [slot for _, slot in present if slot in holder]
    if clash:
        raise ApplyError(f'{ws.name}: the holder VM {ws.holder_vmid} already holds a disk in {", ".join(clash)}; '
                         f'nothing was destroyed')
    for _, slot in present:
        pve.move_disk(ws.vmid, slot, ws.holder_vmid, slot)
    return [n for n, _ in present]


def check_detached(cfg: Config, pve, delete_volumes: bool, say) -> None:
    """Destroying a VM deletes its detached disks too, and only --delete-volumes may delete data: refuse before
    anything is touched, or name them before they go."""
    for ws in cfg.workstations:
        for vmid, tag in ((ws.vmid, 'workstation'), (ws.holder_vmid, 'workstation-data')):
            if pve.vm(vmid) is None or (vmid == ws.holder_vmid and not delete_volumes):
                continue
            conf = pve.vm_config(vmid)
            disks = unused_disks(conf)
            if not disks or tag not in _tags(conf):
                continue
            listed = '; '.join(disks)
            if not delete_volumes:
                raise ApplyError(f'{ws.name}: VM {vmid} has detached disks ({listed}) which destroying it would delete; '
                                 f'nothing was destroyed. Attach them again (qm set {vmid} --scsiN <volume>,serial=...), '
                                 f'or remove them in Proxmox if their data is not needed, or use --delete-volumes.')
            say(f'{ws.name}: deleting the detached disks of VM {vmid} too: {listed}')


def destroy(cfg: Config, pve, host, kiosk_in_scope: bool, delete_volumes: bool = False,
            say=lambda message: None) -> list[str]:
    """Destroy the VMs. Their data volumes stay with a holder VM unless delete_volumes is set."""
    check_detached(cfg, pve, delete_volumes, say)
    destroyed = []
    for ws in cfg.workstations:
        st = pve.vm(ws.vmid)
        if st is None:
            if delete_volumes and pve.vm(ws.holder_vmid) is not None:
                _destroy_holder(ws, pve)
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
        if not delete_volumes:
            keep_volumes(cfg, ws, pve)
        pve.destroy(ws.vmid)
        if delete_volumes and pve.vm(ws.holder_vmid) is not None:
            _destroy_holder(ws, pve)
        destroyed.append(ws.name)
    return destroyed


def _destroy_holder(ws: Workstation, pve) -> None:
    tags = pve.vm_config(ws.holder_vmid).get('tags', '')
    if 'workstation-data' not in tags.replace(';', ',').split(','):
        raise ApplyError(f'{ws.name}: VM {ws.holder_vmid} is not a volume holder; not destroyed')
    pve.destroy(ws.holder_vmid)
