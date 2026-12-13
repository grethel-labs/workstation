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


class ExamplesTest(unittest.TestCase):
    """Each example configuration is valid and uses only keys the schema describes."""

    EXAMPLES = ('examples/config.json', 'examples/workstation.json', 'examples/tv.json')

    def unknown_keys(self, schema, value, root, where='$'):
        if '$ref' in schema:
            schema = root['$defs'][schema['$ref'].rsplit('/', 1)[1]]
        if isinstance(value, dict):
            props = schema.get('properties', {})
            found = [f'{where}.{k}' for k in value if k not in props]
            for k, v in value.items():
                if k in props:
                    found += self.unknown_keys(props[k], v, root, f'{where}.{k}')
            return found
        if isinstance(value, list) and 'items' in schema:
            return [f for i, v in enumerate(value) for f in self.unknown_keys(schema['items'], v, root, f'{where}[{i}]')]
        return []

    def test_examples_valid_and_described(self):
        schema = json.loads((ROOT / 'config/schema.json').read_text())
        for example in self.EXAMPLES:
            with self.subTest(example=example):
                p = ContractTest.run_service(self, 'validate', example)
                self.assertEqual(p.returncode, 0, p.stdout)
                self.assertEqual(self.unknown_keys(schema, json.loads((ROOT / example).read_text()), schema), [])

    def test_two_profiles_differ_only_in_settings(self):
        ws, tv = (json.loads((ROOT / f'examples/{n}.json').read_text()) for n in ('workstation', 'tv'))
        self.assertEqual({k: v for k, v in ws.items() if k not in ('workstations', 'host_display')},
                         {k: v for k, v in tv.items() if k not in ('workstations', 'host_display')})


class HostSetupDocTest(unittest.TestCase):
    def test_install_commands_cover_every_file_the_helper_reads(self):
        import re
        helper = (ROOT / 'host/workstation-host').read_text()
        needed = {'host/' + f for f in re.findall(r"HERE / '([^']+)'", helper)}
        doc = (ROOT / 'docs/operations/host-setup.md').read_text()
        block = doc.split('## 1.', 1)[1].split('```sh', 1)[1].split('```', 1)[0]
        installed = set(re.findall(r'host/[\w./-]+', block))
        self.assertTrue(needed)
        self.assertEqual(needed - installed, set())


if __name__ == '__main__':
    unittest.main()
