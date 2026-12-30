#!/usr/bin/env python3
"""With several network cards, answer through the card a request came in on.

The main table has one default route that wins, so an answer to a network behind the other card's gateway
would leave through the wrong card (and the reverse-path check drops the request). Every card with a gateway
gets a table of its own, used for what carries that card's address as its source. Routes more specific than a
default (attached networks, routes set by hand or by a VPN) still come first. One card: nothing changes.

What the guest starts by itself takes the default route, except to the networks the configuration names for a
card (interfaces[].routes, kept in /etc/workstation-routes.json): they go through that card's gateway.

    routes.py          set the rules from the addresses and gateways of this moment (networkd-dispatcher)
    routes.py clear    remove them
"""
from __future__ import annotations

import ipaddress
import json
import subprocess
import sys
from pathlib import Path

SPECIFIC, PER_CARD = '20000', '20001'  # rule priorities, both before the main table (32766)
TABLE = 200  # plus the interface index
PROTO = '201'  # marks the routes of the configured networks as ours
KEPT = '/etc/workstation-routes.json'


def _gateways(routes: list[dict]) -> dict[str, str]:
    """The gateway of each card, from the default routes."""
    gateways: dict[str, str] = {}
    for route in sorted(routes, key=lambda r: r.get('metric', 0)):
        if route.get('gateway') and route.get('dev'):
            gateways.setdefault(route['dev'], route['gateway'])
    return gateways


def plan(family: str, addresses: list[dict], routes: list[dict]) -> list[list[str]]:
    gateways = _gateways(routes)
    if len(gateways) < 2:
        return []
    out = []
    for link in addresses:
        dev = link.get('ifname')
        own = [a['local'] for a in link.get('addr_info', []) if a.get('scope') == 'global' and a.get('local')]
        if dev not in gateways or not own:
            continue
        table = str(TABLE + link['ifindex'])
        out.append(['ip', family, 'route', 'replace', 'default', 'via', gateways[dev], 'dev', dev, 'onlink',
                    'table', table])
        for address in own:
            out.append(['ip', family, 'rule', 'add', 'from', address, 'lookup', 'main', 'suppress_prefixlength', '0',
                        'priority', SPECIFIC])
            out.append(['ip', family, 'rule', 'add', 'from', address, 'lookup', table, 'priority', PER_CARD])
    return out


def _wanted(commands: list[list[str]]) -> tuple[list, list]:
    """What the commands of plan() make: (rules, routes of the cards' tables), each sorted."""
    rules, routes = [], []
    for c in commands:
        if c[2] == 'rule':
            rules.append((int(c[-1]), c[5], c[7]))
        else:
            routes.append((c[-1], c[6], c[8]))
    return sorted(rules), sorted(routes)


def _there(run, family: str, tables: set[str]) -> tuple[list, list]:
    """The same of what the kernel holds now: our rules, and the default routes of these tables."""
    rules = json.loads(run(['ip', '-j', family, 'rule', 'show']) or '[]')
    routes = json.loads(run(['ip', '-j', family, 'route', 'show', 'table', 'all', 'default']) or '[]')
    return (sorted((r['priority'], r.get('src'), str(r.get('table'))) for r in rules
                   if str(r.get('priority')) in (SPECIFIC, PER_CARD)),
            sorted((str(r.get('table')), r.get('gateway'), r.get('dev')) for r in routes
                   if str(r.get('table')) in tables))


def _networks(run, family: str, defaults: list[dict], networks: dict[str, list[str]]) -> None:
    """Route the configured networks through their card. `replace` swaps a network's old gateway for the new one
    at once, so there is no moment in which it takes the default route."""
    gateways = _gateways(defaults)
    wanted = {(str(net), gateways[dev], dev) for dev, nets in networks.items() if dev in gateways
              for net in map(ipaddress.ip_network, nets) if f'-{net.version}' == family}
    there = {(str(ipaddress.ip_network(r['dst'])), r.get('gateway'), r.get('dev'))
             for r in json.loads(run(['ip', '-j', family, 'route', 'show', 'table', 'main', 'proto', PROTO]) or '[]')
             if r.get('dst') != 'default'}
    for net, gateway, dev in sorted(wanted - there):
        run(['ip', family, 'route', 'replace', net, 'via', gateway, 'dev', dev, 'onlink', 'proto', PROTO])
    named = {net for net, _, _ in wanted}
    for net, gateway, dev in sorted(r for r in there if r[0] not in named):
        run(['ip', family, 'route', 'del', net, 'via', gateway, 'dev', dev, 'proto', PROTO])


def apply(run, clear: bool = False, networks: dict[str, list[str]] | None = None) -> None:
    """run(argv) gives the output, None when the command failed. What is already so is not touched: the hook
    also runs when nothing changed, and removing the rules would let a running stream leave the wrong way."""
    for family in ('-4', '-6'):
        commands = []
        if not clear:
            addresses = json.loads(run(['ip', '-j', family, 'addr', 'show']) or '[]')
            defaults = json.loads(run(['ip', '-j', family, 'route', 'show', 'table', 'main', 'default']) or '[]')
            _networks(run, family, defaults, networks or {})
            commands = plan(family, addresses, defaults)
            rules, tables = _wanted(commands)
            if _there(run, family, {t for t, _, _ in tables}) == (rules, tables):
                continue
        else:
            _networks(run, family, [], {})
        for priority in (SPECIFIC, PER_CARD):
            while run(['ip', family, 'rule', 'del', 'priority', priority]) is not None:
                pass
        for argv in commands:
            run(argv)


def _run(argv: list[str]) -> str | None:
    done = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    if done.returncode != 0 and argv[2:4] != ['rule', 'del']:
        print(f'{" ".join(argv)}: {done.stderr.strip()}', file=sys.stderr)
    return done.stdout if done.returncode == 0 else None


def _kept() -> dict[str, list[str]]:
    try:
        return json.loads(Path(KEPT).read_text())
    except FileNotFoundError:
        return {}


if __name__ == '__main__':
    apply(_run, clear=sys.argv[1:] == ['clear'], networks=_kept())
