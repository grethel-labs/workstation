"""A workstation's interfaces as Proxmox options (net<i>, ipconfig<i>, nameserver), and the
difference between them and a VM's current configuration."""
from __future__ import annotations

import ipaddress
import re

from .config import Interface, Workstation

MODEL = 'virtio'
_NET_KEY = re.compile(r'^net([0-9]+)$')
_IPCONFIG_KEY = re.compile(r'^ipconfig([0-9]+)$')


def net_value(iface: Interface, mac: str | None = None) -> str:
    """net<i>: the configured MAC, else the given one (kept from the VM), else none (Proxmox picks one)."""
    mac = iface.mac or mac
    return f'{MODEL}' + (f'={mac}' if mac else '') + f',bridge={iface.bridge}' + (f',tag={iface.vlan}' if iface.vlan else '')


def ipconfig_value(iface: Interface) -> str:
    if iface.dhcp:
        return 'ip=dhcp'
    v6 = ipaddress.ip_interface(iface.ip).version == 6
    out = ('ip6=' if v6 else 'ip=') + iface.ip
    if iface.gateway:
        out += (',gw6=' if v6 else ',gw=') + iface.gateway
    return out


def nameserver(ws: Workstation) -> str | None:
    servers = list(dict.fromkeys(a for i in ws.interfaces for a in i.dns))
    return ' '.join(servers) or None


def network_options(ws: Workstation) -> dict:
    out = {}
    for n, iface in enumerate(ws.interfaces):
        out[f'net{n}'] = net_value(iface)
        out[f'ipconfig{n}'] = ipconfig_value(iface)
    if nameserver(ws):
        out['nameserver'] = nameserver(ws)
    return out


def _parse_net(value: str) -> dict:
    parts = value.split(',')
    model, _, mac = parts[0].partition('=')
    out = {'model': model, 'mac': mac.upper() or None}
    for part in parts[1:]:
        k, _, v = part.partition('=')
        out[k] = v
    return out


def _parse_kv(value: str) -> dict:
    return dict(part.partition('=')[::2] for part in value.split(',') if part)


def _summary(slot: str, change: str, iface: Interface) -> dict:
    return {'slot': slot, 'change': change, 'name': iface.name, 'bridge': iface.bridge, 'vlan': iface.vlan,
            'address': 'DHCP' if iface.dhcp else iface.ip}


def network_changes(ws: Workstation, conf: dict) -> dict | None:
    """What to set and delete so the VM has the configured interfaces; None when it has them."""
    options, delete, slots = {}, [], []
    for n, iface in enumerate(ws.interfaces):
        current = conf.get(f'net{n}')
        changed = False
        if current is None:
            options[f'net{n}'] = net_value(iface)
            slots.append(_summary(f'net{n}', 'add', iface))
        else:
            cur = _parse_net(current)
            if (cur['model'] != MODEL or cur.get('bridge') != iface.bridge
                    or cur.get('tag') != (str(iface.vlan) if iface.vlan else None)
                    or (iface.mac is not None and cur['mac'] != iface.mac)):
                options[f'net{n}'] = net_value(iface, cur['mac'])
                changed = True
        if _parse_kv(conf.get(f'ipconfig{n}', '')) != _parse_kv(ipconfig_value(iface)):
            options[f'ipconfig{n}'] = ipconfig_value(iface)
            changed = current is not None
        if changed:
            slots.append(_summary(f'net{n}', 'change', iface))
    count = len(ws.interfaces)
    extra = sorted({int(m.group(1)) for k in conf for m in [_NET_KEY.match(k) or _IPCONFIG_KEY.match(k)] if m
                    and int(m.group(1)) >= count})
    for n in extra:
        delete += [k for k in (f'net{n}', f'ipconfig{n}') if k in conf]
        slots.append({'slot': f'net{n}' if f'net{n}' in conf else f'ipconfig{n}', 'change': 'remove'})
    wanted_ns, current_ns = nameserver(ws), conf.get('nameserver')
    if (current_ns or '').split() != (wanted_ns or '').split():
        if wanted_ns:
            options['nameserver'] = wanted_ns
        else:
            delete.append('nameserver')
        slots.append({'slot': 'nameserver', 'change': 'set', 'address': wanted_ns or 'none'})
    if not options and not delete:
        return None
    return {'options': options, 'delete': delete, 'slots': slots}


def describe_slots(slots: list[dict]) -> str:
    parts = []
    for s in slots:
        if s['change'] == 'remove':
            parts.append(f'remove {s["slot"]}')
        elif s['slot'] == 'nameserver':
            parts.append(f'set DNS servers {s["address"]}')
        else:
            where = s['bridge'] + (f' VLAN {s["vlan"]}' if s.get('vlan') else '')
            parts.append(f'{s["change"]} {s["slot"]} {s["name"]} ({where}, {s["address"]})')
    return ', '.join(parts)
