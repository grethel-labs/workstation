# GPU workstation on Proxmox VE: design

Date: 2026-12-12. Status: approved approach (B), written for planning.

## Intent

A workstation is a Linux VM on a Proxmox VE host whose desktop is drawn by the host's
GPU, not by the CPU. The host keeps the GPU as its own main GPU: the physical GPU is not
passed through, the host driver (`amdgpu`) stays in charge and can still drive its own
displays and other workloads (containers using the render node). The VM gets a
**virtual** GPU (virtio-gpu with VirGL for OpenGL and Venus for Vulkan) that forwards its
work to the host GPU.

The workstation is for office and development work **and** for games and 3D work. It must
be reachable in four ways:

| Requirement | Kind |
| --- | --- |
| A single-screen desktop in a web browser | must |
| A multi-screen environment with many windows | must |
| Showing a workstation on a physical HDMI/DP port of the host, selectable | must |
| Several users | must |
| Several screens in the browser | optional |
| Several users at the same time | optional |

## Facts measured in the lab (2026-12-12)

Host: Proxmox VE 9.2.2, QEMU 11.0, Debian 13 packages (virglrenderer 1.1.0, Mesa 25.0.7),
AMD Radeon 8060S (gfx1151, shared memory: 4 GiB VRAM, ~61 GiB GTT). Guest: Ubuntu 26.04
(kernel 7.0, Mesa 26.2.4).

- `vga: virtio-gl` (Proxmox's "VirGL GPU") works unchanged: OpenGL 4.3 in the guest on the
  host's radeonsi; with `blob=on` OpenGL 4.6.
- Venus (Vulkan 1.3 on the host's RADV) works once the host has `virgl-server` (it ships
  `/usr/libexec/virgl_render_server`) and `mesa-vulkan-drivers`. It needs
  `-device virtio-vga-gl,...,blob=on,hostmem=<size>,venus=on` through the VM option `args`
  with `vga: none`. Venus exposes the Vulkan features DXVK and vkd3d-proton need
  (robustness2, transform feedback, graphics pipeline library, descriptor buffer, mesh
  shaders, ray tracing). It exposes no video encode.
- Proxmox lets only `root@pam` set the options `args` and `hookscript`; API tokens cannot.
  A hookscript cannot change the command line of the start that runs it (the config is
  already loaded when `pre-start` runs).
- The guest has no hardware video encoder (VA-API on virgl offers only VideoProc).
  Software H.264 (libx264) at 1080p60 costs about 0.7 of a CPU core.
- KasmVNC 1.5.2 with `-hw3d -drinode /dev/dri/renderD128`: the browser desktop works and
  OpenGL renders on the GPU. Vulkan windows stay black unless the application runs with
  `MESA_VK_WSI_DEBUG=sw` (GPU renders, the finished frame is copied); then vkmark scored
  307 against 332 on a real X server and 497 offscreen.
- Xorg on the virtio-gpu (modesetting with glamor on virgl): OpenGL and Vulkan present
  normally.
- Sunshine 2026.914 (X11 capture, libx264) to Moonlight 6.2.0 running in `cage` on the
  host's HDMI-A-1: 1080p60 H.264, no dropped frames, 5-9 ms processing in the VM, host
  decodes with VA-API in 0.1 ms. The host's other workloads kept running.
- xrdp 0.10.1 from Ubuntu draws on the CPU only (xorgxrdp without glamor): dropped.
- A desktop VM under 3D load used about 0.7 GiB of GTT. GTT is not charged to a VM's or
  container's memory limit; an oversized allocation can exhaust host memory.
- AMD native context (`drm_native_context=on`) exists in QEMU 11 but Debian's
  virglrenderer is built without it and Ubuntu's Mesa without amdgpu-virtio.

## Transports compared (2026-12-12)

Requirements: a desktop in the browser (must), several windows and screens (must), the
host's HDMI/DP port selectable (must), several users (must; at the same time optional),
several screens in the browser (optional).

| Transport | Browser | GPU in the session | Host port | Several users at once | Verdict |
| --- | --- | --- | --- | --- | --- |
| noVNC + a VNC server | yes | depends on the server; plain Xvnc draws on the CPU | no | one server per user | KasmVNC is the better VNC server for it |
| KasmVNC | yes, built in | yes: `-hw3d` renders on the render node (measured: virgl OpenGL, Venus Vulkan with software WSI) | no | one session per user | **chosen for the browser** |
| Guacamole | yes, through a gateway (Tomcat + guacd) | whatever the RDP/VNC backend gives | no | yes | adds a gateway without adding GPU; not needed |
| NoMachine | client; browser only in paid editions | yes | no | paid editions | proprietary licence; not chosen |
| xrdp | through Guacamole only | no (measured: xorgxrdp 0.10.1 without glamor, llvmpipe) | no | yes | dropped |
| IronRDP / RustDesk | RDP library / remote-support tool | not for this setup | no | – | IronRDP has no ready Linux desktop server; RustDesk is remote support, not a session host |
| Sunshine + Moonlight | no official browser client | yes, low-latency game streaming (measured 1080p60, 0 % drops) | **yes**: Moonlight in `cage` on a connector | one console per VM, several viewers | **chosen for games, 3D and the host port** |

## Approaches

- **A: one GPU desktop per VM, everything mirrors it.** Moonlight, the host port and a
  browser mirror all show the same desktop on the virtio-gpu. Simple, but one user per VM
  and weak multi-screen support in the browser. Not chosen.
- **B: two kinds of session per VM (chosen by the owner, 2026-12-12).** Browser sessions
  with KasmVNC (one per user, at the same time, several screens as browser windows,
  GPU-rendered) plus one GPU-console session on the virtio-gpu, streamed by Sunshine to
  Moonlight clients and to a kiosk on a host port, for games and 3D.
- **C: AMD native context.** Near-native speed and a hardware encoder in the guest, but
  needs self-built virglrenderer on the host and Mesa in the guest. Deferred until
  distributions ship it.

## Goals

1. `bin/service` creates, starts, inspects, checks and removes workstation VMs on a
   Proxmox VE host from one JSON configuration, with a preview (`plan`) before any change.
2. Each VM gets a virtual GPU profile: `virgl` (OpenGL only, no root needed) or `venus`
   (OpenGL + Vulkan, default).
3. Browser sessions (KasmVNC) for every configured user, over TLS, several screens possible.
4. One GPU console per VM: a desktop on the virtio-gpu, auto-login of one configured user,
   Sunshine for Moonlight clients, games and 3D.
5. A host kiosk per display connector: shows a chosen workstation's GPU console full
   screen on a chosen HDMI/DP connector, with keyboard, mouse, gamepad and audio of the
   host; switchable off and to another VM by configuration.
6. Several users: local accounts in the guest; one VM per user is the default, several
   users in one VM is allowed.
7. GPU memory is budgeted: `apply` refuses a VM whose `hostmem` does not fit the host's
   free GTT with a margin.
8. Everything is proven live in the lab, including a real 3D game and a Direct3D program
   through DXVK.

## Non-goals (this project)

- Installing a workstation from OpsTend's web app. OpsTend's application adapters run
  containers; a VM application kind would be a new OpsTend feature. OpsTend already sees
  the VM as a Proxmox guest (power, snapshots, backup, console) through its Proxmox
  adapter; this project documents that.
- FreeIPA enrollment (the `directory` service is a scaffold); planned next.
- libvirt hosts, Windows guests, AMD native context, GPU passthrough, SR-IOV.
- `backup`, `restore`, `upgrade` operations (they keep returning `not_implemented`;
  Proxmox backups of the VM work as for any guest).

## Anti-goals

- The host loses its GPU, its console or its other GPU workloads.
- A secret in Git, cloud-init, logs, IaC state, the Proxmox VM config or `plan` output.
- A session reachable from outside the allowed networks; certificate checks switched off
  as a normal setting.
- A host-wide root SSH key that can do anything on the host.

## Design

### Parts

```
bin/service              CLI: validate, plan, apply, status, health, destroy
workstation/             Python package, standard library only
  config.py              load + validate config (config/schema.json), secret references
  proxmox.py             Proxmox VE API client (API token, CA pinning)
  hostchannel.py         SSH to the host's restricted helper
  guest.py               SSH provisioning of the guest
  plan.py                desired vs. observed state -> list of steps
  budget.py              GTT budget check
host/workstation-host    root helper installed on the host (forced command)
host/kiosk/              kiosk unit + launcher for cage + Moonlight
guest/provision.sh       idempotent guest setup (run over SSH as root)
guest/files/             unit files and configs copied into the guest
```

### Two channels to the host

1. **Proxmox API with an API token** (privileges: VM.Allocate, VM.Config.*, VM.PowerMgmt,
   VM.Audit, Datastore.AllocateSpace, Datastore.Audit, SDN.Use on the bridge). Used for
   everything Proxmox allows a token to do: create the VM, import the cloud image disk,
   cloud-init (user, SSH key, network), start, stop, status, destroy. TLS is verified;
   the host's CA or certificate fingerprint is part of the configuration.
2. **Host channel: SSH to a restricted root helper.** The operator installs
   `host/workstation-host` once (`bin/service host-install --print` prints the exact
   steps; it is not run remotely). An `authorized_keys` entry for root with
   `command="/usr/local/sbin/workstation-host",restrict` lets one dedicated key run only
   this helper. The helper accepts a fixed set of verbs, validates every argument with
   strict patterns and logs each call to the journal:
   - `prepare` - install `virgl-server`, `mesa-vulkan-drivers`, `cage`, `seatd`,
     `libopengl0`, `libva-drm2`, `libva-x11-2`, `libva-wayland2`, `mesa-va-drivers`;
     install the pinned Moonlight AppImage (checked SHA-256) under
     `/opt/workstation/moonlight`; create the system user `ws-kiosk`; idempotent.
   - `facts` - JSON: GPU render node, GTT total/used, connectors and their status,
     installed package versions, helper version.
   - `gpu VMID PROFILE HOSTMEM_MIB` - write the `args` and `vga` options for `venus`, or
     remove `args` and set `vga: virtio-gl` for `virgl`; refuses VMs not tagged
     `workstation`.
   - `kiosk set CONNECTOR VMID ADDRESS` / `kiosk off CONNECTOR` / `kiosk status` -
     configure and (re)start `workstation-kiosk@CONNECTOR.service`.
   - `kiosk pair CONNECTOR ADDRESS` - start Moonlight pairing and print the PIN request id
     (the CLI completes pairing through Sunshine's API in the guest).

   With profile `virgl` and no kiosk, the host channel is not needed at all.

### Configuration (JSON, `config/schema.json`)

```json
{
  "service": "workstation",
  "environment": "lab",
  "proxmox": {
    "url": "https://pve.example:8006",
    "node": "pve1",
    "token_id": "workstation@pve!svc",
    "token_secret": {"ref": "env:WS_PVE_TOKEN"},
    "tls_fingerprint": "AB:CD:...",
    "host_channel": {"address": "pve.example", "key": {"ref": "file:/run/secrets/ws_host_key"},
                     "known_host": "pve.example ssh-ed25519 AAAA..."}
  },
  "defaults": {"storage": "local-lvm", "bridge": "vmbr0", "image": "local:import/ubuntu-26.04.img"},
  "workstations": [
    {
      "name": "ws-anna", "vmid": 9480, "cores": 8, "memory_mib": 8192, "disk_gib": 64,
      "network": {"ip": "10.0.0.80/24", "gateway": "10.0.0.1", "dns": ["10.0.0.1"]},
      "gpu": {"profile": "venus", "hostmem_mib": 4096},
      "users": [{"name": "anna", "password": {"ref": "env:WS_PW_ANNA"}, "console": true}],
      "browser": {"enabled": true, "allowed_networks": ["10.0.0.0/24"]},
      "stream": {"enabled": true, "allowed_networks": ["10.0.0.0/24"]}
    }
  ],
  "host_displays": [{"connector": "HDMI-A-1", "workstation": "ws-anna"}]
}
```

- Secrets are only references: `env:NAME` or `file:/path`. They are resolved at run time,
  passed to the guest over SSH stdin, never written to cloud-init, the VM config, logs or
  plan output (`plan` shows `<secret env:WS_PW_ANNA>`).
- Exactly one user per workstation may have `console: true`: the user logged in on the GPU
  console. Every user gets a browser session.
- `examples/config.json` becomes a complete, secret-free example; `validate` accepts any
  configuration that matches the schema and the rules above.

### Proxmox VM

Created by the API: q35, OVMF not needed (SeaBIOS), `cpu: host`, virtio-scsi, disk
imported from the configured cloud image, cloud-init drive with user `wsadmin`, the
provisioning SSH public key, static network; `agent: 1`; `tags: workstation`; `serial0`
socket; audio `ich9-intel-hda` with driver `none` is not used (Sunshine captures a virtual
sink in the guest). VirGL profile: `vga: virtio-gl,memory=256`. Venus profile: host channel
sets `vga: none` and
`args: -display egl-headless,gl=core -device virtio-vga-gl,id=vga,bus=pcie.0,addr=0x1,blob=on,hostmem=<N>M,venus=on`.
Proxmox's own console (noVNC) keeps working in both profiles.

### Guest provisioning (`guest/provision.sh`, idempotent)

Run over SSH as `wsadmin` with sudo after cloud-init finishes. Installs from Ubuntu
26.04: Xfce, LightDM, Xorg, mesa-utils, vulkan-tools, PipeWire/WirePlumber, nftables;
KasmVNC and Sunshine from their pinned GitHub release packages with checked SHA-256.

- **Users:** create each user, set the password from stdin, add to `render`, `video`,
  `input`.
- **GPU console:** LightDM on the virtio-gpu with auto-login of the console user into
  Xfce (X11). Sunshine runs as that user's systemd user service with `capture = x11`,
  `encoder = software`, its web UI bound to 127.0.0.1 only, its admin credentials random
  and stored root-only in the guest. A PipeWire null sink is the default sink so games
  have audio to stream. `uinput` access for gamepads.
- **Browser sessions:** one `workstation-kasm@USER.service` per user running
  `vncserver :N -hw3d -drinode /dev/dri/renderD128` with TLS (a certificate generated in
  the guest, its SHA-256 fingerprint reported by `status`), port `8443+N`, basic auth with
  the user's password, an Xfce session. Vulkan inside browser sessions runs with
  `MESA_VK_WSI_DEBUG=sw` set in the session environment. Several screens: KasmVNC's
  display manager opens one browser window per screen.
- **Firewall:** nftables, inbound allowed only for SSH (provisioning network), KasmVNC
  ports and Sunshine ports from `allowed_networks`, and nothing else.

### Host kiosk

`workstation-kiosk@CONNECTOR.service` runs as `ws-kiosk` (groups `video`, `render`,
`input`, `audio`, `_seatd`) on its own VT:
`cage -d -- moonlight stream ADDRESS Desktop --display-mode fullscreen` with
`WLR_DRM_CONNECTORS=CONNECTOR`, `LIBSEAT_BACKEND=seatd`, `QT_QPA_PLATFORM=xcb`, Moonlight's
home under `/var/lib/workstation/kiosk/CONNECTOR`. Resolution and frame rate follow the
connector's preferred mode, capped at 1920x1080@60 by default (setting). Restart on
failure; when the VM is off the unit waits and retries. `kiosk off` stops it and the host
console returns to that connector.

### Plan, apply, status, health, destroy

- `plan`: reads the configuration, queries Proxmox (and `facts` if the host channel is
  configured), prints the steps per workstation and kiosk (create VM, set GPU profile,
  start, provision, configure kiosk, ...) and the GTT budget. No changes.
- `apply`: runs the steps in order, stops at the first failure with a clear message, is
  safe to repeat.
- `status`: per workstation: VM state, GPU profile and renderer seen in the guest,
  browser session URLs and certificate fingerprints, Sunshine state, kiosk state per
  connector.
- `health`: in the guest: `glxinfo` renderer contains `virgl`, `vulkaninfo` shows a Venus
  device (venus profile), every KasmVNC unit active and its port answering TLS, Sunshine
  active; on the host: kiosk unit active when configured. Exit 0 healthy, 1 unhealthy.
- `destroy`: stops and removes the listed workstation VMs (requires `--yes`), turns off
  kiosks showing them.

Exit codes stay as in `docs/contract.md`: 0 success, 2 invalid configuration, 3 not
implemented, 4 unsupported, plus 1 for a failed operation or unhealthy result.

### GTT budget

Before creating or starting a venus VM: `free = gtt_total - gtt_used`; require
`hostmem_mib + 4096 MiB margin <= free` for all VMs that are about to start, otherwise
refuse with the numbers. The margin is a setting.

## Decisions after the builder check (2026-12-12, my calls unless marked)

1. **Multi-screen (must).** Read as: a person can work with several physical screens.
   Delivered in this order: (a) KasmVNC browser sessions, one browser window per screen,
   each can be full screen on its own monitor; (b) the GPU console gets `screens: 1..4`
   virtio-gpu outputs (one X screen spanning all heads), shown by the host kiosk on as many
   connectors and streamed to Moonlight with one Sunshine instance per head (one Moonlight
   window per monitor). (b) is phase 2 of this project and starts with a lab spike; if a
   part of it does not work, the README says so and (a) remains the multi-screen path.
   *Result 2026-12-12:* (a) works and was tested live. (b) did not: the second head stays
   disconnected under `egl-headless`, Sunshine streams one head, and the lab host has one
   monitor, so the host side cannot be tested. `screens` > 1 is refused until that changes.
2. **Host displays.** One kiosk compositor per host (seat0) drives all selected
   connectors; all input devices of the host go to it. One workstation is shown at a time
   (`host_display: {workstation, connectors: [...]}`); with several heads, head *n* goes
   to connector *n*. Several workstations on different connectors at once would need
   multi-seat and is not supported. `host_display: null` (or `kiosk off`) gives the
   connectors back to the host console.
3. **Moonlight and kiosk together.** Sunshine allows two concurrent clients
   (`channels = 2`): a remote Moonlight client and the kiosk see the same picture and share
   input; each extra 1080p60 stream costs about 0.7 CPU core. The kiosk never kicks a
   remote client.
4. **GPU budget for every start.** The helper installs a Proxmox hookscript
   (`workstation-gpu-guard`) on workstation VMs; at `pre-start` it refuses the start when
   `gtt_used + hostmem + margin > gtt_total` or when host `MemAvailable < memory + hostmem +
   margin`. Running VMs count with their real GTT use (measured), the starting VM with its
   full `hostmem`. Starts from the Proxmox UI, OpsTend or `onboot` are covered. `apply`
   runs the same check earlier for a clear message.
5. **TLS of browser sessions.** A certificate and key can be given as secret references
   (`browser.tls: {cert, key}`); without them the guest generates a self-signed
   certificate and `status` prints its SHA-256 fingerprint for comparison. Access through
   the `gateway` service and certificates from `directory` come with those services.
6. **Where the CLI runs.** On a machine that reaches the Proxmox API and the guests'
   network directly (in the lab: the host or a lab VM). The config gets
   `provisioning: {ssh_key: <ref>, ssh_public_key: "...", source_network: "CIDR"}`; the
   guest firewall allows SSH only from `source_network`. The cloud images have no guest
   agent, so provisioning uses SSH; provisioning installs `qemu-guest-agent` so OpsTend's
   Proxmox adapter sees addresses afterwards.
7. **Console user.** The console user gets no browser session by default (two Xfce
   sessions of one user conflict); `browser: true` on that user overrides it.
8. **Restore of Venus VMs.** Proxmox lets only root restore a config with `args`; a
   restore through an API token fails for Venus VMs. Documented; restoring as root and
   then running `apply` repairs everything. The helper gets no restore verb.

## Constraints

- Python 3.10+ standard library only for the CLI (as today); guest and host scripts are
  POSIX shell or bash with `set -eu`.
- No container runtime is assumed on the work machine; nothing is built into images.
- Proxmox VE 9 with QEMU >= 10 for Venus; virglrenderer with Venus enabled (Debian 13).
- Lab tests run on one shared host: one live test at a time, GTT watched.

## Testing

- Unit tests with a fake Proxmox API (local HTTP server) and a fake host channel/guest
  runner: config validation incl. secret leaks into plan output, plan steps, budget
  refusals, idempotent apply, helper argument validation (shell tests for
  `workstation-host`).
- Live acceptance on the lab host, written down in `docs/operations/acceptance.md`:
  create two workstations (venus and virgl), two users each; browser session with two
  screens; Vulkan in the browser session; GPU console streamed to Moonlight and to the
  kiosk on HDMI; a 3D game (SuperTuxKart) and a Direct3D 11 program through Wine + DXVK;
  switching the kiosk between VMs and off; destroy.

## Left to the builder

- Exact KasmVNC, Sunshine and Moonlight pins and their checksums (latest at build time).
- Port numbering scheme details, file layout inside `guest/files/`.
- How the CLI waits for cloud-init and the guest agent (poll with timeouts).
- Wording of messages and README updates (state only what exists and was tested).
