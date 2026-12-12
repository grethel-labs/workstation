import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ContractTest(unittest.TestCase):
    def run_service(self, op, config='examples/config.json'):
        return subprocess.run([str(ROOT / 'bin/service'), op, '--config', str(ROOT / config), '--format', 'json'],
                              capture_output=True, text=True)

    def test_unimplemented_fails(self):
        for op in ('backup', 'restore', 'upgrade'):
            p = self.run_service(op)
            self.assertEqual(p.returncode, 3)
            self.assertEqual(json.loads(p.stdout)['result'], 'not_implemented')

    def test_missing_config_fails(self):
        self.assertEqual(self.run_service('validate', 'missing.json').returncode, 2)

    def test_schema_matches_loader_top_level(self):
        schema = json.loads((ROOT / 'config/schema.json').read_text())
        example = json.loads((ROOT / 'examples/config.json').read_text())
        self.assertTrue(set(example) <= set(schema['properties']))
        self.assertEqual(set(schema['required']), {'service', 'environment', 'proxmox', 'provisioning', 'defaults', 'workstations'})


if __name__ == '__main__':
    unittest.main()
