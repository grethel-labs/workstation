import os
import sys
import unittest
import urllib.parse
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from fakepve import FakePve, have_openssl  # noqa: E402
from workstation.config import load_config  # noqa: E402
from workstation.proxmox import ProxmoxClient, PveError  # noqa: E402

TOKEN = 'tok-0123456789-secret'


@unittest.skipUnless(have_openssl(), 'openssl is needed for the fake API')
class ProxmoxClientTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakePve()
        self.cfg = load_config(ROOT / 'examples/config.json')
        os.environ['WS_PVE_TOKEN'] = TOKEN
        self.pcfg = replace(self.cfg.proxmox, url=self.fake.url, tls_fingerprint=self.fake.fingerprint)

    def tearDown(self):
        self.fake.close()
        os.environ.pop('WS_PVE_TOKEN', None)

    def client(self, **kw):
        return ProxmoxClient(replace(self.pcfg, **kw))

    def test_token_header(self):
        self.assertIsNone(self.client().vm(9480))
        self.assertEqual(self.fake.requests[-1]['auth'], f'PVEAPIToken=workstation@pve!service={TOKEN}')

    def test_fingerprint_mismatch_sends_nothing(self):
        wrong = 'AA:' * 31 + 'AA'
        with self.assertRaises(PveError) as ctx:
            self.client(tls_fingerprint=wrong).vm(9480)
        self.assertIn(wrong, str(ctx.exception))
        self.assertIn(self.fake.fingerprint, str(ctx.exception))
        self.assertEqual(self.fake.requests, [])

    def test_ca_file_verifies(self):
        # the fake's cert is for CN=fakepve, not 127.0.0.1: hostname check fails -> PveError
        with self.assertRaises(PveError):
            self.client(tls_fingerprint=None, tls_ca=str(self.fake.cert)).vm(9480)

    def test_create_vm_reserved_cores_and_balloon(self):
        ws = replace(self.cfg.workstations[0], reserved_cores=2, memory_min_mib=4096)
        self.client().create_vm(ws, self.cfg.defaults, self.cfg.provisioning)
        create = next(r for r in self.fake.requests if r['method'] == 'POST' and r['path'].endswith('/qemu'))
        self.assertEqual((create['form']['cpuunits'], create['form']['balloon']), ('2000', '4096'))

    def test_create_vm_parameters(self):
        ws = self.cfg.workstations[0]
        self.client().create_vm(ws, self.cfg.defaults, self.cfg.provisioning)
        create = next(r for r in self.fake.requests if r['method'] == 'POST' and r['path'].endswith('/qemu'))
        f = create['form']
        expected = {
            'vmid': '9480', 'name': 'ws-games', 'cores': '8', 'memory': '8192', 'cpu': 'host', 'machine': 'q35',
            'ostype': 'l26', 'scsihw': 'virtio-scsi-pci',
            'scsi0': 'local-lvm:0,import-from=local:import/ubuntu-26.04-server-cloudimg-amd64.qcow2',
            'ide2': 'local-lvm:cloudinit', 'boot': 'order=scsi0', 'net0': 'virtio,bridge=vmbr0',
            'ipconfig0': 'ip=10.0.0.80/24,gw=10.0.0.1', 'nameserver': '10.0.0.1', 'ciuser': 'wsadmin',
            'agent': 'enabled=1', 'serial0': 'socket', 'tags': 'workstation', 'vga': 'virtio-gl,memory=256',
        }
        for key, value in expected.items():
            self.assertEqual(f.get(key), value, key)
        self.assertEqual(urllib.parse.unquote(f['sshkeys']), self.cfg.provisioning.ssh_public_key)
        resize = next(r for r in self.fake.requests if r['path'].endswith('/resize'))
        self.assertEqual(resize['method'], 'PUT')
        self.assertEqual(resize['form'], {'disk': 'scsi0', 'size': '64G'})
        for r in self.fake.requests:
            self.assertNotIn(TOKEN, r['raw'])

    def test_create_vm_two_interfaces(self):
        from test_interfaces import LAN, MGMT, with_interfaces
        from workstation.config import parse_config
        cfg = parse_config(with_interfaces(MGMT, {**LAN, 'vlan': 20, 'mac': 'bc:24:11:00:00:01'}))
        self.client().create_vm(cfg.workstations[0], cfg.defaults, cfg.provisioning)
        f = next(r for r in self.fake.requests if r['method'] == 'POST' and r['path'].endswith('/qemu'))['form']
        self.assertEqual({k: f.get(k) for k in ('net0', 'ipconfig0', 'net1', 'ipconfig1', 'nameserver', 'net2')},
                         {'net0': 'virtio,bridge=vmbr1', 'ipconfig0': 'ip=10.0.0.80/24,gw=10.0.0.1',
                          'net1': 'virtio=BC:24:11:00:00:01,bridge=vmbr0,tag=20', 'ipconfig1': 'ip=dhcp',
                          'nameserver': '10.0.0.1', 'net2': None})

    def test_set_config_deletes_slots(self):
        self.fake.vms[9480] = {'status': 'stopped', 'config': {}}
        self.client().set_config(9480, net1='virtio,bridge=vmbr0', delete='net2,ipconfig2')
        post = [r for r in self.fake.requests if r['method'] == 'POST'][-1]
        self.assertEqual(post['form'], {'net1': 'virtio,bridge=vmbr0', 'delete': 'net2,ipconfig2'})

    def test_vm_status_and_lifecycle(self):
        c = self.client()
        ws = self.cfg.workstations[1]
        c.create_vm(ws, self.cfg.defaults, self.cfg.provisioning)
        self.assertEqual(c.vm(9481)['status'], 'stopped')
        c.start(9481)
        self.assertEqual(c.vm(9481)['status'], 'running')
        self.assertEqual(c.vm_config(9481)['tags'], 'workstation')
        c.shutdown(9481)
        c.destroy(9481)
        self.assertIsNone(c.vm(9481))
        delete = [r for r in self.fake.requests if r['method'] == 'DELETE'][-1]
        self.assertEqual(delete['query'], {'purge': '1', 'destroy-unreferenced-disks': '1'})

    def test_volume_calls(self):
        c = self.client()
        self.fake.vms[9480] = {'status': 'stopped', 'config': {'scsi1': 'local-lvm:vm-9480-disk-1,serial=WSHOME,size=2G'}}
        c.create_holder(109480, 'ws-games-data')
        self.assertEqual(c.vm_config(109480)['tags'], 'workstation-data')
        c.move_disk(9480, 'scsi1', 109480, 'scsi1')
        move = [r for r in self.fake.requests if r['path'].endswith('/move_disk')][-1]
        self.assertEqual(move['form'], {'disk': 'scsi1', 'target-vmid': '109480', 'target-disk': 'scsi1'})
        self.assertIn('scsi1', c.vm_config(109480))
        c.resize_disk(109480, 'scsi1', 300)
        resize = [r for r in self.fake.requests if r['path'].endswith('/resize')][-1]
        self.assertEqual(resize['form'], {'disk': 'scsi1', 'size': '300G'})

    def test_wait_raises_on_failed_task(self):
        c = self.client()
        upid = self.fake._task(ok=False)
        with self.assertRaises(PveError) as ctx:
            c.wait(upid, timeout=5)
        self.assertIn('command failed', str(ctx.exception))

    def test_http_error_is_pveerror(self):
        self.fake.fail_paths['/api2/json/nodes/pve1/qemu/9480/config'] = (403, 'Permission check failed')
        self.fake.vms[9480] = {'status': 'stopped', 'config': {}}
        with self.assertRaises(PveError) as ctx:
            self.client().vm_config(9480)
        self.assertIn('403', str(ctx.exception))

    def test_unreachable(self):
        with self.assertRaises(PveError):
            self.client(url='https://127.0.0.1:1').vm(9480)


if __name__ == '__main__':
    unittest.main()
