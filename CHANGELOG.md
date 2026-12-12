# Changelog

Releases are published by `.github/workflows/release.yml` on every merge to `main` that
calls for one; the notes of each [GitHub release](https://github.com/grethel-labs/workstation/releases) are the changelog from
then on, written from the Conventional Commit titles of the merged pull requests
([rules](https://github.com/grethel-labs/.github/blob/main/actions/README.md)). This file
keeps the history before that.

## 0.1.0 (2026-12-12)

- `bin/service` implements `validate`, `plan`, `apply`, `status`, `health` and `destroy` for
  GPU workstation VMs on Proxmox VE 9: virgl (OpenGL) and Venus (Vulkan) GPU profiles with
  no passthrough, KasmVNC browser sessions per user over TLS, a Sunshine-streamed GPU
  console, and a Moonlight kiosk on the host's HDMI/DP port that reconnects by itself.
- Host helper (`host/workstation-host`, reached by an SSH forced command) prepares the host,
  runs the kiosk and installs a GPU-memory guard as a Proxmox hookscript.
- Guest provisioner (`guest/provision.py`) for Ubuntu 26.04: users, Xfce, lightdm console
  that never locks, Sunshine, KasmVNC, nftables firewall that replaces only its own table.
- Tested live on one Proxmox VE 9.2 host, including the Proxmox API token path
  ([acceptance run](docs/operations/acceptance.md)).
- New logo in the family of OpsTend's mark (`assets/brand/`, [branding](docs/branding.md)). The README is rewritten with diagrams drawn by excaliplant from `docs/diagrams/*.puml`; `scripts/render-diagrams.sh` renders them, and `tests/test_diagrams.py` checks that the drawings match their sources.
- Initial documentation and local validation scaffold; deployment is not implemented.
- Documentation states what exists, without plans. `capabilities.planned` in `service.yaml` is renamed to `not_implemented`. The shared architecture diagram is removed.
