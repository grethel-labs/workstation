# GPU Workstation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `bin/service` creates and runs Linux workstation VMs on Proxmox VE whose desktops are drawn by the host GPU (VirGL/Venus), reachable in the browser (KasmVNC), by Moonlight (Sunshine) and on a host HDMI/DP port (kiosk).

**Architecture:** A stdlib-only Python package `workstation/` behind `bin/service` talks to Proxmox through its API (token) and to the host through one restricted root helper over SSH (`host/workstation-host`, Python). Guests are provisioned over SSH by `guest/provision.py` with secrets on stdin. A Proxmox hookscript enforces the GPU memory budget on every start; a systemd unit on the host runs `cage` + Moonlight as kiosk.

**Tech Stack:** Python 3.10+ standard library (CLI, host helper, guest provisioner), unittest, Proxmox VE 9 API, OpenSSH client, Ubuntu 26.04 guests, KasmVNC, Sunshine, Moonlight AppImage, cage/seatd.

**Spec:** `docs/superpowers/specs/2026-12-12-gpu-workstation-design.md`

## Global Constraints

- Python 3.10+ standard library only, in the CLI, the host helper and the guest provisioner.
- Secrets only as references `env:NAME` or `file:/path`; never in Git, cloud-init, the VM config, logs, argv of remote commands, or `plan`/`status` output (shown as `<secret env:NAME>`).
- Exit codes: 0 success, 1 failed operation or unhealthy, 2 invalid configuration, 3 not implemented, 4 unsupported.
- `backup`, `restore`, `upgrade` keep returning `not_implemented` (exit 3).
- TLS to Proxmox is always verified: by CA file or by pinned SHA-256 fingerprint.
- Venus device args, verbatim: `-display egl-headless,gl=core -device virtio-vga-gl,id=vga,bus=pcie.0,addr=0x1,blob=on,hostmem=<N>M,venus=on` (+ `,max_outputs=<S>` when screens > 1), with `vga: none`. VirGL: `vga: virtio-gl,memory=256`.
- Every VM created gets the Proxmox tag `workstation`; the helper refuses VMs without it.
- GTT margin default 4096 MiB, memory margin default 4096 MiB.
- Host packages: `virgl-server mesa-vulkan-drivers cage seatd libopengl0 libva-drm2 libva-x11-2 libva-wayland2 mesa-va-drivers`.
- Documentation states only what exists and was tested (repo rule); CHANGELOG updated with behaviour changes; `python3 -m unittest discover -s tests` passes.

## Review Focus

- A secret that ends up in a remote command line (visible in `ps` on host/guest) instead of stdin: tests assert argv never contains a resolved secret.
- Helper argument injection (`; rm -rf /`, `--args` in a VMID, a connector like `HDMI-A-1 x`): helper refuses with exit 2 and runs nothing; tests in Task 3.
- `apply` run twice: second run makes no changes and succeeds; test in Task 7.
- A Venus VM started outside `apply` (Proxmox UI) without enough GTT: hookscript refuses; test in Task 3.
- Proxmox unreachable / wrong fingerprint: clear error, exit 1, no partial state; test in Task 2.

---

### Task 1: Configuration model and `validate`

**Files:**
- Create: `workstation/__init__.py`, `workstation/config.py`
- Modify: `config/schema.json`, `examples/config.json`, `bin/service`
- Test: `tests/test_config.py`; remove the scaffold-only expectations from `tests/test_scaffold.py` that this changes

**Interfaces:**
- Produces:
  - `class ConfigError(ValueError)`
  - `@dataclass(frozen=True) SecretRef(kind: str, value: str)`; `.resolve() -> str`; `str()` -> `<secret env:NAME>`
  - dataclasses `User(name, password: SecretRef, console: bool, browser: bool)`, `Network(ip: str, gateway: str, dns: list[str])`, `Gpu(profile: str, hostmem_mib: int)`, `Access(enabled: bool, allowed_networks: list[str], tls_cert: SecretRef|None, tls_key: SecretRef|None)`, `Workstation(name, vmid, cores, memory_mib, disk_gib, network, gpu, screens: int, users: list[User], browser: Access, stream: Access)`, `HostChannel(address, key: SecretRef, known_host: str)`, `Proxmox(url, node, token_id, token_secret: SecretRef, tls_fingerprint: str|None, tls_ca: str|None, host_channel: HostChannel|None)`, `Provisioning(ssh_key: SecretRef, ssh_public_key: str, source_network: str)`, `Defaults(storage, bridge, image)`, `HostDisplay(workstation: str, connectors: list[str], resolution: str, fps: int)`, `Config(environment, proxmox, provisioning, defaults, workstations, host_display: HostDisplay|None, gtt_margin_mib: int, mem_margin_mib: int)`
  - `load_config(path: str|Path) -> Config`

- [ ] **Step 1: Write failing tests** `tests/test_config.py`:
  - `test_example_loads`: `load_config('examples/config.json')` returns 2 workstations, first has `gpu.profile == 'venus'`.
  - `test_secret_str_hides_value`: `str(SecretRef('env','X'))=='<secret env:X>'`; resolve reads `os.environ['X']`; `file:` reads and strips one trailing newline; missing → `ConfigError`.
  - `test_rejects` (subTests, each a mutated copy of the example → `ConfigError`): name `Bad_Name`, duplicate vmid, two console users, profile `cuda`, hostmem 256, screens 5, connector `HDMI-A-1;x`, `venus` without `host_channel`, `host_display` without `host_channel`, `http://` url, CIDR `10.0.0.0/33`, plain-string password (not a ref), unknown key anywhere.
  - `test_console_user_browser_default_false`: console user without `browser` → `browser False`; other users → `True`.
  - `bin/service validate` on the example → exit 0, JSON `{"result":"valid","workstations":2}`; on a broken file → exit 2.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_config -v` → FAIL (module missing).
- [ ] **Step 3: Implement `workstation/config.py`** with the rules from the spec: names `^[a-z][a-z0-9-]{1,30}$`, user names `^[a-z_][a-z0-9_-]{0,30}$`, vmid 100–999999999, profile `virgl|venus`, hostmem 512–32768 (ignored for virgl), screens 1–4 (default 1), connectors `^(HDMI-A|DP|eDP|DVI-D)-[0-9]{1,2}$`, resolution `^[0-9]{3,4}x[0-9]{3,4}$` default `1920x1080`, fps 30–144 default 60, `ipaddress` for CIDRs/addresses, unknown keys rejected. Rewrite `config/schema.json` to describe the same structure (draft 2020-12) and `examples/config.json` as a secret-free example with two workstations (one venus with 2 users, one virgl) and a `host_display`. `bin/service` keeps argparse ops; `validate` uses `load_config`; other ops unchanged for now.
- [ ] **Step 4: Run** `python3 -m unittest discover -s tests -v` → PASS.
- [ ] **Step 5: Commit** `feat: configuration model with secret references`.

### Task 2: Proxmox API client

**Files:**
- Create: `workstation/proxmox.py`, `tests/fakepve.py` (threaded HTTPS fake with self-signed cert generated by `openssl` at test start; skip test class if `openssl` missing)
- Test: `tests/test_proxmox.py`

**Interfaces:**
- Consumes: `Proxmox`, `Workstation`, `Defaults`, `Provisioning` from Task 1.
- Produces: `class PveError(RuntimeError)`; `class ProxmoxClient` with `__init__(cfg: Proxmox)`, `get(path) -> Any`, `post(path, **data) -> Any`, `put(path, **data) -> Any`, `delete(path, **params) -> Any`, `wait(upid: str, timeout: float = 900) -> None`, `vm(vmid) -> dict|None` (status/current or None on 404/500 "does not exist"), `vm_config(vmid) -> dict`, `create_vm(ws: Workstation, defaults: Defaults, prov: Provisioning) -> None`, `start(vmid)`, `shutdown(vmid, timeout=120)`, `destroy(vmid)`.

- [ ] **Step 1: Write failing tests**: token header is `PVEAPIToken=<id>=<secret>`; fingerprint mismatch → `PveError` mentioning both fingerprints and no request body sent; matching fingerprint works; `create_vm` posts exactly: `vmid,name,cores,memory,cpu=host,machine=q35,ostype=l26,scsihw=virtio-scsi-pci,scsi0=<storage>:0,import-from=<image>,ide2=<storage>:cloudinit,boot=order=scsi0,net0=virtio,bridge=<bridge>,ipconfig0=ip=<ip>,gw=<gw>,nameserver=<dns joined by space>,ciuser=wsadmin,sshkeys=<urlencoded pubkey>,agent=enabled=1,serial0=socket,tags=workstation` plus `vga=virtio-gl,memory=256`, then a `PUT .../resize` to `<disk_gib>G`; the token secret appears in no request body; `wait` polls `tasks/<upid>/status` until `stopped` and raises on `exitstatus != OK`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** with `urllib.request` and an `ssl` context: CA file → default verification; fingerprint → fetch peer cert with `ssl.get_server_certificate`, compare SHA-256 (colon hex, case-insensitive), then `cadata=` that PEM with `check_hostname=False` (cert is pinned).
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: Proxmox API client with pinned TLS`.

### Task 3: Host helper, GPU guard hookscript

**Files:**
- Create: `host/workstation-host` (Python, executable), `host/workstation-gpu-guard` (Python hookscript), `host/kiosk/workstation-kiosk.service`, `host/kiosk/kiosk-launch` (sh)
- Test: `tests/test_host_helper.py` (runs the helper with `WS_HOST_ROOT=<tmpdir>` and a `PATH` of stub `qm`, `pvesm`, `apt-get`, `systemctl`, `systemd-run`, `useradd`, `curl`, `sha256sum` that log their argv)

**Interfaces:**
- Produces (verbs from `SSH_ORIGINAL_COMMAND`, parsed with `shlex.split`; output JSON on stdout; exit 0 ok, 1 failed, 2 refused):
  - `prepare` → `{"installed":[...],"moonlight":"6.2.0","snippets":true}`; installs packages, Moonlight AppImage to `/opt/workstation/moonlight` after SHA-256 check (pin in the script), user `ws-kiosk` (groups video render input audio _seatd), enables `seatd`, adds `snippets` to storage `local` content, copies the guard to `/var/lib/vz/snippets/workstation-gpu-guard`, installs the kiosk unit.
  - `facts` → `{"render_node","gtt_total_mib","gtt_used_mib","mem_available_mib","connectors":{"HDMI-A-1":"connected",...},"packages":{...},"helper":"0.1.0"}`
  - `gpu VMID PROFILE HOSTMEM_MIB SCREENS`
  - `kiosk set ADDRESS CONNECTORS RESOLUTION FPS` (CONNECTORS comma-separated), `kiosk off`, `kiosk status`, `kiosk pair ADDRESS PIN`, `kiosk pair-status`
  - Guard: `workstation-gpu-guard VMID PHASE`; on `pre-start` reads `qm config VMID`, parses `hostmem=(\d+)M` from `args` and `memory`, reads GTT/MemAvailable, exit 1 with a one-line reason if `gtt_used + hostmem + 4096 > gtt_total` or `mem_available < memory + hostmem + 4096`; other phases exit 0. Margins overridable in `/etc/workstation/guard.env`.
  - `WS_HOST_ROOT` prefixes every file path (`/sys`, `/proc`, `/etc`, `/opt`, `/var`) for tests.

- [ ] **Step 1: Write failing tests**: each verb's happy path (argv logged by stubs, e.g. `gpu 9480 venus 4096 2` → `qm set 9480 --vga none --args "<verbatim args>,max_outputs=2" --hookscript local:snippets/workstation-gpu-guard`; `gpu 9481 virgl 0 1` → `qm set 9481 --vga virtio-gl,memory=256 --delete args`); refusals with exit 2 and no stub called for: VMID `9480;ls`, profile `x`, hostmem `99999`, connector `HDMI-A-1 x`, address `1.2.3.4;id`, PIN `12a4`, unknown verb, empty command, VM without tag `workstation`; `facts` from a fake sysfs tree; guard refuses when GTT short, refuses when memory short, allows otherwise, ignores `post-stop`; `kiosk set` writes `/etc/workstation/kiosk.env` with `WS_ADDRESS`, `WLR_DRM_CONNECTORS`, `WS_RESOLUTION`, `WS_FPS` and runs `systemctl enable --now workstation-kiosk.service`; `kiosk off` runs `systemctl disable --now`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** helper and guard; every call logged with `logger -t workstation-host`. Kiosk unit: `User=ws-kiosk`, `TTYPath=/dev/tty7`, `StandardInput=tty`, `EnvironmentFile=/etc/workstation/kiosk.env`, `Environment=LIBSEAT_BACKEND=seatd QT_QPA_PLATFORM=xcb XDG_RUNTIME_DIR=/run/workstation-kiosk HOME=/var/lib/workstation/kiosk`, `RuntimeDirectory=workstation-kiosk`, `ExecStart=/opt/workstation/kiosk-launch`, `Restart=always`, `RestartSec=5`. `kiosk-launch` execs `cage -d -- /opt/workstation/moonlight/AppRun stream "$WS_ADDRESS" Desktop --resolution "$WS_RESOLUTION" --fps "$WS_FPS" --display-mode fullscreen`. `kiosk pair` runs the same environment as a transient `systemd-run --uid=ws-kiosk` unit `workstation-kiosk-pair` with `pair ADDRESS --pin PIN` after stopping the kiosk unit; `pair-status` reports `paired|pending|failed` from that unit's state and exit code.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: restricted host helper, GPU guard and kiosk unit`.

### Task 4: Host channel and GPU budget

**Files:**
- Create: `workstation/ssh.py`, `workstation/budget.py`
- Test: `tests/test_ssh_budget.py`

**Interfaces:**
- Consumes: `HostChannel`, `SecretRef`, `Workstation`, `Config`.
- Produces:
  - `class RemoteError(RuntimeError)`
  - `class SshRunner`: `__init__(address: str, user: str, key: SecretRef, known_hosts: str|None, state_dir: Path)`; `run(command: list[str], stdin: str|None = None, timeout: float = 600) -> str`; `copy(local: Path, remote: str) -> None`. With `known_hosts` → `StrictHostKeyChecking=yes` and that line in a temp file; without → `accept-new` into `state_dir/known_hosts`. An `env:` key is written to a 0600 temp file and removed afterwards. Argv built as a list (no shell on the local side); remote command joined with `shlex.join`.
  - `class HostHelper(runner: SshRunner)`: `facts() -> dict`, `prepare() -> dict`, `gpu(vmid, profile, hostmem_mib, screens) -> None`, `kiosk_set(address, connectors, resolution, fps)`, `kiosk_off()`, `kiosk_status() -> dict`, `kiosk_pair(address, pin)`, `kiosk_pair_status() -> str`
  - `check_budget(facts: dict, starting: list[Workstation], gtt_margin_mib: int, mem_margin_mib: int) -> list[str]` (empty = fits; else one message per problem with the numbers)
- [ ] **Step 1: Write failing tests**: `SshRunner` builds argv with `-i <keyfile>`, `-o BatchMode=yes`, `-o StrictHostKeyChecking=yes`, `-o UserKnownHostsFile=<file containing the known_host line>`; `run` passes stdin and never puts stdin content in argv (subprocess patched); non-zero exit → `RemoteError` with stderr tail; temp key file deleted after `run`; `check_budget`: venus 4096 with gtt free 6000 → one message naming `4096`, `4096` margin and `6000`; virgl VMs count 0 GTT; memory shortage message; fits → `[]`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: SSH runner, host helper client and GPU budget`.

### Task 5: Guest provisioner

**Files:**
- Create: `guest/provision.py`, `guest/files/` (`workstation-kasm@.service`, `kasmvnc.yaml.tmpl`, `xstartup`, `lightdm-autologin.conf.tmpl`, `sunshine.conf.tmpl`, `sunshine.service` (user unit drop-in), `nftables.conf.tmpl`, `vulkan-sw-wsi.sh` for `/etc/profile.d` used only by browser sessions via `xstartup`), `workstation/guest.py`
- Test: `tests/test_guest.py`

**Interfaces:**
- Consumes: `SshRunner`, `Workstation`, `Provisioning`.
- Produces:
  - `guest/provision.py` reads one JSON document on stdin: `{"users":[{"name","password","console","browser","display":N}], "screens":S, "browser":{"enabled","allowed_networks","tls_cert","tls_key"}, "stream":{"enabled","allowed_networks"}, "source_network": CIDR, "pins": {...}}`, prints a JSON result `{"kasm":[{"user","port","fingerprint"}],"sunshine":bool,"renderer":str,"vulkan":str}`. Idempotent. `WS_GUEST_ROOT` + `WS_GUEST_DRYRUN=1` make it write files under a temp root and log commands instead of running them (tests).
  - Subcommands (argv[1]): `apply` (default), `health` → `{"renderer","vulkan","kasm":{user:bool},"sunshine":bool}`, `sunshine-accept PIN NAME` (reads Sunshine admin creds from `/etc/workstation/sunshine-admin` 0600, GETs `https://127.0.0.1:47990/api/pin` pending list, POSTs `{"pairing_id","pin","name"}`).
  - `workstation/guest.py`: `class Guest(runner: SshRunner)`: `wait_ready(timeout=900)` (polls `cloud-init status --wait`), `provision(ws: Workstation, prov: Provisioning) -> dict` (copies `guest/` to `/var/lib/workstation/`, runs `sudo python3 /var/lib/workstation/provision.py apply` with the JSON on stdin; passwords resolved here), `health() -> dict`, `sunshine_accept(pin, name)`.
  - Ports: KasmVNC user *i* (0-based, browser users only) on display `:10+i`, port `8443+i`.
  - Pins (in `provision.py`, latest at build time with SHA-256): KasmVNC `kasmvncserver_ubuntu_resolute_<v>_amd64.deb`, Sunshine `sunshine_<v>-1+ubuntu26.04_amd64.deb`.
- [ ] **Step 1: Write failing tests** (dry-run mode): users created and added to `render,video,input`; passwords go to `chpasswd` via stdin (logged command has no password); console user gets LightDM autologin file and Sunshine unit, no KasmVNC unit unless `browser: true`; two browser users → units `workstation-kasm@<user>.service` with displays `:10`,`:11` and ports `8443`,`8444`; kasmvnc.yaml has `require_ssl: true`; nftables allows 22 only from `source_network`, 8443–8444 from browser networks, 47984-48010 from stream networks, nothing else; Sunshine conf has `capture = x11`, `encoder = software`, `channels = 2`, web UI bound to localhost; `xstartup` of browser sessions exports `MESA_VK_WSI_DEBUG=sw`; packages include `qemu-guest-agent` (enabled) and PipeWire with a null sink set as default for the console user; a udev rule gives group `input` access to `/dev/uinput`; running `apply` twice writes identical files; `Guest.provision` never places a password in argv.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: guest provisioner for browser sessions, GPU console and Sunshine`.

### Task 6: Planner

**Files:**
- Create: `workstation/plan.py`
- Test: `tests/test_plan.py`

**Interfaces:**
- Consumes: `Config`, `ProxmoxClient.vm/vm_config`, `HostHelper.facts/kiosk_status`, `check_budget`.
- Produces: `@dataclass Step(kind: str, target: str, detail: dict)` with kinds `create_vm`, `set_gpu`, `start_vm`, `provision`, `kiosk_set`, `kiosk_off`, `kiosk_pair`; `@dataclass Plan(steps: list[Step], budget: list[str], observed: dict)`; `make_plan(cfg: Config, pve, host: HostHelper|None) -> Plan`; `render(plan, fmt: str) -> str` (secrets only as `str(SecretRef)`).
- Rules: missing VM → `create_vm`, `set_gpu`, `start_vm`, `provision`; existing VM whose `vga`/`args` differ from the profile → `set_gpu` (+ restart note); stopped → `start_vm`; `provision` always (idempotent); `host_display` set and kiosk differs → `kiosk_pair` (if not paired) + `kiosk_set`; `host_display` null and kiosk running → `kiosk_off`.
- [ ] **Step 1: Write failing tests** with fake pve/host objects for each rule above, plus: plan JSON contains no resolved secret (env var set to a marker, marker absent from output); budget messages appear in `plan.budget`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: planner`.

### Task 7: CLI operations plan, apply, status, health, destroy

**Files:**
- Modify: `bin/service`, `service.yaml` (capabilities), `docs/contract.md`
- Create: `workstation/cli.py`, `workstation/apply.py`
- Test: `tests/test_cli.py` (fake PVE from Task 2, fake host/guest runners injected via `WS_TEST_FAKES=<module>` env hook used only by tests), update `tests/test_scaffold.py`

**Interfaces:**
- Consumes: everything above.
- Produces: `main(argv: list[str]) -> int`; `bin/service OP --config PATH [--format human|json] [--only NAME] [--yes]`; `apply(cfg, pve, host, guest_factory) -> dict`; status JSON per workstation `{"vm":state,"profile","renderer","browser":[{"user","url","fingerprint"}],"sunshine":bool}` + `{"kiosk":{...}}`.
- [ ] **Step 1: Write failing tests**: `plan` exit 0 and makes no POST/PUT/DELETE; `apply` on an empty fake creates both VMs, calls `gpu` only for venus, provisions, sets kiosk, exit 0; second `apply` issues no `create_vm`/`set_gpu`/`kiosk_set`; budget failure → exit 1, nothing created; `destroy` without `--yes` → exit 2, with `--yes` stops+deletes and turns kiosk off if it showed that VM; `health` unhealthy guest → exit 1; `backup` → exit 3; Proxmox fingerprint mismatch → exit 1 with message, no changes.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: plan, apply, status, health and destroy`.

### Task 8: Docs, diagrams, CI

**Files:**
- Modify: `README.md`, `CHANGELOG.md`, `SECURITY.md`, `deploy/README.md`, `docs/operations/README.md`, `integration/opstend/README.md`, `docs/diagrams/*.puml` (+ rendered SVGs via `scripts/render-diagrams.sh`), `.github/workflows/check.yml` (add `python3 -m py_compile host/* guest/provision.py`)
- Create: `docs/operations/host-setup.md` (helper install: copy file, `authorized_keys` line `command="/usr/local/sbin/workstation-host",restrict ssh-ed25519 ...`, API token + role privileges `VM.Allocate VM.Config.CDROM VM.Config.CPU VM.Config.Cloudinit VM.Config.Disk VM.Config.HWType VM.Config.Memory VM.Config.Network VM.Config.Options VM.PowerMgmt VM.Audit Datastore.AllocateSpace Datastore.AllocateTemplate Datastore.Audit SDN.Use`), `docs/operations/acceptance.md` (filled in Task 9)
- [ ] **Step 1:** Update docs to what exists (no plans), diagrams re-rendered, `tests/test_diagrams.py` passes.
- [ ] **Step 2: Run** `python3 -m unittest discover -s tests -v` → PASS.
- [ ] **Step 3: Commit** `docs: GPU workstation usage, host setup and limits`.

### Task 9: Live acceptance, phase 1 (lab host)

**Files:**
- Create: `docs/operations/acceptance.md` (results with date, versions, numbers); lab config only under `/srv/claude-work` (never committed)

- [ ] **Step 1:** Install helper on the lab host per `host-setup.md`, create API token + role; `bin/service plan` → expected steps.
- [ ] **Step 2:** `apply` two workstations (venus: 2 users; virgl: 1 user) on the lab bridge; `health` exit 0; `glxinfo`/`vulkaninfo` show virgl/Venus.
- [ ] **Step 3:** Browser: Playwright opens both users' KasmVNC sessions over TLS (fingerprint matches `status`), screenshot shows desktop; Vulkan (`vkcube`) visible in a browser session; second screen opened through KasmVNC's display manager.
- [ ] **Step 4:** Kiosk on HDMI-A-1 shows the venus VM (grim screenshot); start SuperTuxKart and a D3D11 sample through Wine + DXVK on the GPU console, record FPS; a second Moonlight client (Moonlight on a lab VM or the host) connects at the same time.
- [ ] **Step 5:** Guard: start the venus VM from `qm start` with `hostmem` raised above free GTT → refused; `kiosk` switch to the virgl VM and `host_display: null` → host console back; `apply` again → no changes; `destroy --yes`.
- [ ] **Step 6:** Write results to `acceptance.md`, commit `docs: live acceptance on Proxmox VE 9.2`.

### Task 10: Multi-head GPU console (phase 2, spike first)

**Files:**
- Modify: `host/workstation-host` (`max_outputs`), `guest/provision.py` (Xorg layout for S heads, one Sunshine instance per head: `output_name`, ports offset by 100 per head, units `sunshine@<n>`), `host/kiosk/kiosk-launch` (one Moonlight per connector needs one compositor with several outputs: use `cage` only for one head; for S>1 use `sway` with a generated config placing Moonlight window *n* on connector *n*), `workstation/config.py` (screens > 1 requires stream), tests for each
- [ ] **Step 1 (spike, lab only):** VM with `max_outputs=2`: Xorg spans two heads; two Sunshine instances each capture one head; two Moonlight clients show one head each; sway on the host puts them on two connectors. Record what works.
- [ ] **Step 2:** For each part that worked: failing test, implement, pass, commit `feat: multi-head GPU console`. For parts that did not: README states the limit.
- [ ] **Step 3:** Live check on the lab host; add results to `acceptance.md`; commit.
