<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo-dark.svg">
    <img src="assets/brand/logo-light.svg" alt="workstation by Grethel Labs" width="399">
  </picture>
</p>

<p align="center"><b>Linux workstation VMs with a streamed desktop, for a fleet run by OpsTend.</b></p>

A workstation is a Linux VM on Proxmox VE or libvirt with FreeIPA identities, whose
desktop is streamed with Sunshine to a Moonlight client over a VPN. This repository is the
place for the configuration, the [OpsTend](https://github.com/grethel-labs/opstend) adapter
and the tests of that service. Today it holds a scaffold of the service contract.

**Status: scaffold.** Nothing is deployed by this repository. No service and no OpsTend
adapter exist; no upstream software is bundled or pinned.

[Service contract](docs/contract.md) · [OpsTend integration](integration/opstend/README.md) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)

## What it is for

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/purpose-dark.svg">
  <img src="docs/diagrams/purpose-light.svg" alt="A person uses a Moonlight client, which reaches Sunshine in a Linux VM through the VPN; the VM gets Linux identities from FreeIPA. None of it is implemented here.">
</picture>

This repository contains no VM definition, no enrollment and no streaming configuration.

## What exists

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/repository-dark.svg">
  <img src="docs/diagrams/repository-light.svg" alt="bin/service reads examples/config.json, which config/schema.json describes; the tests run every operation; integration/opstend has no adapter">
</picture>

## In an OpsTend fleet

OpsTend runs applications on its hosts through adapters. This repository has no
adapter, so OpsTend cannot install a workstation from it. None of OpsTend's slots is about
workstations.

## Run it

**With OpsTend:** not possible; there is no adapter.

**By hand** (Python 3.10+, no dependencies, no network access):

```sh
./bin/service validate --config examples/config.json --format json
./bin/service status --config examples/config.json --format json
```

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/service-contract-dark.svg">
  <img src="docs/diagrams/service-contract-light.svg" alt="validate and status answer with exit code 0, every other operation with not_implemented and exit code 3, an invalid configuration with exit code 2">
</picture>

| Operation | Result | Exit code |
| --- | --- | --- |
| `validate` | `valid` – the example configuration only | 0 |
| `status` | `scaffold` – observes no deployment | 0 |
| `plan`, `apply`, `health`, `backup`, `restore`, `upgrade`, `destroy` | `not_implemented` | 3 |
| any, with a missing or different configuration | `invalid_config` | 2 |

The only accepted configuration is the [example](examples/config.json)
(`{"service": "workstation", "environment": "example"}`, described by
[config/schema.json](config/schema.json)); it holds no secrets.

## Security

- `bin/service` reads one local file, opens no connection and prints no configuration
  content.
- Rules for this repository ([AGENTS.md](AGENTS.md)): secrets only from protected
  references at runtime, never in Git, logs, cloud-init, images or IaC state; no service
  published without explicit approval; certificate verification is never switched off as
  a normal setting.
- No firewall or network policy is configured by this scaffold. Report vulnerabilities as
  described in [SECURITY.md](SECURITY.md).

## Tests

| Check | What it proves |
| --- | --- |
| `tests/test_scaffold.py` | the service contract and its exit codes |
| `tests/test_diagrams.py` | the diagrams match their sources |

```sh
python3 -m unittest discover -s tests
```

CI runs it on every push and pull request.

## Diagrams

PlantUML in [`docs/diagrams/`](docs/diagrams/), drawn with
[excaliplant](https://github.com/grethel-labs/excaliplant) in the Grethel Labs light and
dark themes. After changing a source, run `scripts/render-diagrams.sh` (Node.js 20+) and
commit the result.

## Related

[directory](https://github.com/grethel-labs/directory) · [gateway](https://github.com/grethel-labs/gateway) · [OpsTend](https://github.com/grethel-labs/opstend). No integration with them is implemented here.

## License

Own code: [Apache-2.0](LICENSE) ([decision](docs/adr/0001-license.md)); upstream licences
and brand rights stay separate. Logo: [docs/branding.md](docs/branding.md).

> **AI assistance notice:** created with substantial AI assistance. Review it before
> relying on it; it is not production-ready.
