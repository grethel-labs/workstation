"""The guest firewall loaded into throwaway network namespaces (needs nft and unprivileged user
namespaces; skipped where they are missing, e.g. on CI runners that forbid them)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))

from test_guest import PROVISION, document  # noqa: E402

NFT = shutil.which('nft') or ('/usr/sbin/nft' if Path('/usr/sbin/nft').exists() else None)

# This namespace is the guest: management 10.0.0.85/24 on g0 (default route), LAN 10.0.1.23/24 on g1.
# The management host 10.0.0.1 sits behind g0; a LAN host 10.0.1.50 behind g1 also forges 10.0.0.1.
SCRIPT = r'''
set -e
ip link set lo up
unshare -n sleep 30 >/dev/null 2>&1 & MG=$!
unshare -n sleep 30 >/dev/null 2>&1 & LAN=$!
sleep 0.3
ip link add g0 type veth peer name p0; ip link set p0 netns $MG
ip link add g1 type veth peer name p1; ip link set p1 netns $LAN
ip addr add 10.0.0.85/24 dev g0; ip link set g0 up
ip addr add 10.0.1.23/24 dev g1; ip link set g1 up
ip route add default via 10.0.0.1
nsenter -t $MG -n sh -c 'ip link set lo up; ip addr add 10.0.0.1/24 dev p0; ip link set p0 up'
nsenter -t $LAN -n sh -c 'ip link set lo up; ip addr add 10.0.1.50/24 dev p1; ip addr add 10.0.0.1/32 dev p1;
                          ip link set p1 up; ip route add 10.0.0.0/16 dev p1'
"$NFT" -f "$RULES"
python3 -c 'import socket,time; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("0.0.0.0",22)); s.listen(); time.sleep(20)' >/dev/null 2>&1 & SSHD=$!
sleep 0.5
syn() { nsenter -t $1 -n python3 -c "
import socket
s=socket.socket(); s.settimeout(1.5); s.bind(('$2',0))
try: s.connect(('$3',22)); print('reached')
except OSError: print('blocked')"; }
count() { "$NFT" list table inet workstation | sed -n 's/.*dport 22 counter packets \([0-9]*\).*/\1/p'; }
echo "mgmt=$(syn $MG 10.0.0.1 10.0.0.85)"
before=$(count)
syn $LAN 10.0.0.1 10.0.1.23 >/dev/null
echo "forged_accepted=$(( $(count) - before ))"
kill $MG $LAN $SSHD 2>/dev/null || true
'''


def usable() -> bool:
    if NFT is None or shutil.which('unshare') is None or shutil.which('ip') is None or shutil.which('nsenter') is None:
        return False
    probe = '"$NFT" list ruleset && ip link add a0 type veth peer name b0 && unshare -n true'
    try:
        return subprocess.run(['unshare', '-rn', 'sh', '-c', probe], capture_output=True, timeout=20,
                              env=dict(os.environ, NFT=NFT)).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(usable(), 'needs nft, ip, nsenter and unprivileged user namespaces')
class FirewallNamespaceTest(unittest.TestCase):
    def rules(self, tmp, doc):
        env = dict(os.environ, WS_GUEST_ROOT=f'{tmp}/root', WS_GUEST_DRYRUN='1', WS_GUEST_CMDLOG=f'{tmp}/log')
        p = subprocess.run([sys.executable, str(PROVISION), 'apply'], input=json.dumps(doc), capture_output=True, text=True,
                           env=env)
        self.assertEqual(p.returncode, 0, p.stdout)
        text = Path(tmp, 'root/etc/nftables.conf').read_text()
        # only SSH from the management network, with a counter to see what the rule accepted
        keep = [line for line in text.splitlines() if not (' saddr ' in line and ' dport ' in line)]
        i = next(n for n, line in enumerate(keep) if 'udp sport 547' in line)
        keep.insert(i + 1, '        ip saddr 10.0.0.0/24 tcp dport 22 counter accept')
        path = Path(tmp, 'rules.nft')
        path.write_text('\n'.join(keep) + '\n')
        return path

    def run_script(self, doc):
        with tempfile.TemporaryDirectory() as tmp:
            rules = self.rules(tmp, doc)
            p = subprocess.run(['unshare', '-rn', 'bash', '-c', SCRIPT], capture_output=True, text=True, timeout=60,
                               env=dict(os.environ, NFT=NFT, RULES=str(rules)))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return dict(line.split('=', 1) for line in p.stdout.split() if '=' in line)

    def test_forged_management_source_dropped_with_several_interfaces(self):
        out = self.run_script(document(source_network='10.0.0.0/24', reverse_path_filter=True))
        self.assertEqual(out, {'mgmt': 'reached', 'forged_accepted': '0'})

    def test_without_the_check_a_forged_source_reaches_the_rule(self):
        # why the check exists: the single-interface table accepts the forged SYN (its answer goes elsewhere)
        out = self.run_script(document(source_network='10.0.0.0/24'))
        self.assertEqual(out['mgmt'], 'reached')
        self.assertNotEqual(out['forged_accepted'], '0')


if __name__ == '__main__':
    unittest.main()
