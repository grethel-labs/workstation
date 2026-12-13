# Several network interfaces Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A workstation may have several NICs (bridge, VLAN, MAC, DHCP or static, one gateway), planned and applied as an explicit step, with a guest firewall that still opens services only to allowed source networks.

**Architecture:** `config.py` parses `interfaces` (or maps the old `network` block to one interface); a new `workstation/network.py` turns interfaces into Proxmox options and compares them with a VM's config; `plan.py` emits `set_network`, `apply.py` runs it; the guest gets `reverse_path_filter` and reports addresses.

**Tech Stack:** Python 3.10+ standard library, Proxmox VE 9 API, cloud-init, nftables.

**Spec:** `docs/superpowers/specs/2026-12-13-multiple-interfaces-design.md`

## Global Constraints

- A configuration with a `network` block produces the same create payload, the same plan and the same nftables file as before.
- Plan output, step details and the guest document carry no secret.
- `python3 -m unittest discover -s tests` passes after every task.
- Examples use only placeholder addresses (10.0.0.x, 10.0.1.x).

## Review Focus

- A VM created by 0.1.x (`net0: virtio=<MAC>,bridge=vmbr0`, `ipconfig0: ip=…,gw=…`, `nameserver`) gets no `set_network` — Task 2 test `test_legacy_vm_has_no_network_step`.
- Removing an interface deletes `net<j>` and `ipconfig<j>` and nothing else — Task 2 test `test_removed_interface_is_deleted`.
- A rewritten slot keeps the MAC Proxmox generated — Task 2 test `test_changed_bridge_keeps_mac`.
- A stopped VM gets `set_network` without restart, followed by `start_vm` — Task 2 test `test_stopped_vm_network_change_no_restart`.
- A single-interface guest firewall is byte-identical to before — Task 3 test `test_single_interface_has_no_reverse_path_check`.

---

### Task 1: Configuration

**Files:** Modify `workstation/config.py`, `config/schema.json`; Test `tests/test_config.py`

**Interfaces:**
- Produces: `Interface(name: str, bridge: str, vlan: int | None, mac: str | None, dhcp: bool, ip: str | None, gateway: str | None, dns: list[str])`; `Workstation.interfaces: list[Interface]`; `Workstation.network` → `interfaces[0]`; `Workstation.address` → management address; `Defaults.bridge: str | None`.

- [ ] Write failing tests: legacy `network` maps to one interface `main` on `defaults.bridge`; two gateways rejected; bad bridge name; VLAN 0 and 4095 rejected; `dhcp` with `ip` rejected; neither rejected; gateway with DHCP rejected; first interface DHCP rejected; `network` with `interfaces` rejected; source network outside management without its gateway rejected; duplicate bridge+tag, overlapping static networks, multicast MAC, duplicate MAC rejected; more than 3 DNS together rejected; `defaults.bridge` missing with `network` rejected, allowed with `interfaces`.
- [ ] Run them, see them fail; implement `_interfaces(...)`; run, see them pass; update the schema; commit.

### Task 2: Proxmox options, plan and apply

**Files:** Create `workstation/network.py`; Modify `workstation/proxmox.py`, `workstation/plan.py`, `workstation/apply.py`; Test `tests/test_network.py`, `tests/test_plan.py`, `tests/test_proxmox.py`, `tests/test_cli.py`

**Interfaces:**
- Produces: `net_value(iface, mac=None) -> str`, `ipconfig_value(iface) -> str`, `nameserver(ws) -> str | None`, `network_options(ws) -> dict`, `network_changes(ws, conf) -> dict | None` returning `{'options': {...}, 'delete': [...], 'slots': [...]}`; step `set_network` with detail `{'vmid', 'options', 'delete', 'slots', 'restart'}`.

- [ ] Failing tests: create payload for two interfaces (`net1: virtio,bridge=vmbr0`, `ipconfig1: ip=dhcp`, VLAN, MAC, IPv6); legacy payload unchanged; plan adds `set_network` (only that step besides `provision`) for a new interface; removal; MAC kept; stopped VM; apply shuts down, posts the options with `delete`, starts, forgets the host key.
- [ ] Implement, run, commit.

### Task 3: Guest

**Files:** Modify `workstation/guest.py`, `guest/provision.py`, `workstation/apply.py` (status); Test `tests/test_guest.py`

- [ ] Failing tests: guest document has `reverse_path_filter`; with it the nftables file has the `prerouting` chain with `fib saddr . iif oif missing drop` and its exceptions, and the input rules carry no interface match besides `iif lo`; without it the file equals the previous output; `health` reports `addresses` parsed from `ip -j addr`; `status` passes them on.
- [ ] Implement, run, commit.

### Task 4: Examples and documentation

**Files:** `examples/workstation.json`, `examples/tv.json`, `README.md`, `docs/contract.md`, `docs/operations/host-setup.md`

- [ ] Two interfaces in both examples (management static on `vmbr1`, LAN DHCP on `vmbr0`); `validate` and the scaffold tests pass; docs describe interfaces, `set_network`, firewall and the VLAN privilege; commit.
