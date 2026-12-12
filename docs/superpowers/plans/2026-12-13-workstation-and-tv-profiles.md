# Workstation and TV profiles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Produce the workstation VM and the TV VM on cn-0001 from two configuration files with the same code, with the mood as a live, shared look.

**Architecture:** New optional settings flow config → plan steps → Proxmox API / host helper verbs / guest document; the guest provisioner gains modules for software bundles, rice and mood, the TV session, ambilight and CEC. Everything new is off unless a setting asks for it.

**Tech Stack:** Python 3.10+ standard library (CLI, host helper, guest), Proxmox VE 9 API, QEMU SPICE GL, KasmVNC `kasmxproxy`, Flathub, HyperHDR.

**Spec:** `docs/superpowers/specs/2026-12-13-workstation-and-tv-profiles-design.md`, `docs/superpowers/specs/2026-12-13-mood-service-design.md`

## Global Constraints

- A 0.1.0 configuration keeps its meaning; every new key is optional.
- Secrets only as `env:`, `file:` or `openbao:` references, resolved at run time; never in Git, logs, cloud-init, plan output or the VM config.
- Host helper arguments are checked against strict patterns; the helper refuses VMs not tagged `workstation`.
- `python3 -m unittest discover -s tests` passes after every task.

## Review Focus

- A 0.1.0 config (no new keys) plans exactly the steps it planned before — `test_plan` keeps its old cases.
- `host_display.mode: direct` with a `stream`-only workstation (no console user) must still validate: direct needs no Sunshine — test in Task 1.
- `usb.host_devices` changed to an empty list must remove the devices from the VM — test in Task 3.
- `mood --set` with an unknown mood id fails with exit 2 before contacting anything — test in Task 5.
- An `openbao:` reference without an `openbao` section is a configuration error at load time — test in Task 1.

---

### Task 1: Configuration

**Files:** Modify `workstation/config.py`, `config/schema.json`; Test `tests/test_config.py`

**Interfaces — Produces:** `Workstation.reserved_cores: int | None`, `memory_min_mib: int | None`, `session: str ('desktop'|'tv')`, `bundles: list[str]`, `mood: str`, `usb: Usb(host_devices: list[str], remote: str)`, `tv: Tv(apps: list[str], jellyfin_url: str | None)`, `ambilight: Ambilight | None`, `cec: bool`, `Access.mirror_console: bool`; `HostDisplay.mode: str ('stream'|'direct')`; `Config.openbao: OpenBao | None`; `SecretRef('openbao', 'mount/path#field')` resolved through `SecretRef.resolve()` with a module-level resolver set by `parse_config`.

- [ ] Tests: defaults for a 0.1.0 config; `reserved_cores` > `cores` refused; `memory_min_mib` > `memory_mib` refused; unknown bundle refused; `session: tv` needs a console user; `usb.host_devices` pattern `^[0-9a-f]{4}:[0-9a-f]{4}$`, at most 4; `host_display.mode: direct` without stream enabled accepted; `stream` mode still needs stream; `openbao:` ref without `openbao` section refused; ambilight/tv/cec only with `session: tv`.
- [ ] Implement; run tests; commit.

### Task 2: Proxmox resources

**Files:** Modify `workstation/proxmox.py`, `workstation/plan.py`, `workstation/apply.py`; Test `tests/test_plan.py`, `tests/test_proxmox.py`

- [ ] Tests: `create_vm` sends `cpuunits=2000` for `reserved_cores: 2` and `balloon=8192`; plan adds `set_resources` (cores, memory, balloon, cpuunits) when the VM config differs, applied with `set_config` (takes effect at next start for memory; the plan says so); no step for a 0.1.0 config whose VM matches.
- [ ] Implement; run; commit.

### Task 3: Host side: direct display, USB, guard

**Files:** Modify `host/workstation-host`, `host/workstation-gpu-guard`, `host/kiosk/kiosk-session`, `workstation/plan.py`, `workstation/apply.py`, `workstation/ssh.py`; Test `tests/test_host_helper.py`, `tests/test_plan.py`

**Interfaces:** helper verbs `gpu VMID PROFILE HOSTMEM SCREENS [headless|spice WIDTHxHEIGHT]`, `usb VMID none|ID[,ID…]`; `HostHelper.gpu(vmid, profile, hostmem, screens, display='headless', resolution=None)`, `HostHelper.usb(vmid, ids)`; plan `gpu_args(profile, hostmem, screens, display, resolution, vmid)`.

- [ ] Tests: spice args string exact; virgl + direct uses args too; `usb` sets `usb0..` and deletes the rest, refuses bad ids; guard creates `/run/workstation` at pre-start and chgrps the socket at post-start; kiosk `set` writes `WS_MODE` and `WS_SOCKET`; plan has no `kiosk_pair` in direct mode; `set_usb` step when the VM's usbN differ (including removal).
- [ ] Implement; run; commit.

### Task 4: Guest provisioner

**Files:** Create `guest/bundles.py`, `guest/mood.py`, `guest/moods.json`, `guest/tvhome.py`, `guest/tvhome/index.html`, `guest/ambilight.py`; Modify `guest/provision.py`, `workstation/guest.py`; Test `tests/test_guest.py`, new `tests/test_mood.py`

- [ ] Tests (dry-run root): bundle packages and flatpaks logged; mood document written and rice files created for the console user with the mood colours; `session: tv` writes the Openbox session, tv-home unit and app list; `mirror_console` adds a `kasmxproxy` session; ambilight writes HyperHDR settings with 240 LEDs in the given order; wallpaper SVG contains the mood colours; `mood.py` rejects colours not matching `#RRGGBB`.
- [ ] Implement; run; commit.

### Task 5: `bin/service mood`

**Files:** Modify `workstation/cli.py`, `workstation/guest.py`; Test `tests/test_cli.py`

- [ ] Tests: `mood --set ocean` calls `Guest.set_mood` with the palette document for each workstation; unknown id → exit 2; `--only` limits it.
- [ ] Implement; run; commit.

### Task 6: Examples and docs

**Files:** Create `examples/workstation.json`, `examples/tv.json`; Modify `README.md`, `docs/contract.md`, `docs/operations/host-setup.md`, `SECURITY.md`, `CHANGELOG.md` (no: release notes come from the PR title)

- [ ] Both examples validate (`test_scaffold`); docs state only what was tested live.

### Task 7: Live on cn-0001

- [ ] Destroy lab VMs 9485/9486 through `bin/service destroy`; `apply` workstation and TV configs; `health`; screenshots (Playwright for browser paths, `grim` for HDMI); USB/IP attach; mood change live; record in `docs/operations/acceptance-2026-12-13.md`, including everything untested.
