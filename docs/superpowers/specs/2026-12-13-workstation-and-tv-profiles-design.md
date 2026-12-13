# Two machines from one code base: workstation and TV — design

Date: 2026-12-13. Status: decided by the builder from the owner's brief (the owner was not
available for questions); every call is listed under *Rulings* with what it costs if it
is wrong.

## Intent

The owner wants two VMs on the Proxmox host cn-0001, both produced by `bin/service`
from a configuration file, with no code fork between them:

| | Workstation | TV |
| --- | --- | --- |
| Memory | up to 24 GiB, as cn-0001 allows | up to 8 GiB |
| CPU | 8 cores at most, 2 reserved | 4 cores at most, 2 reserved |
| GPU | virtual, best 3D available | virtual, smooth 4K picture |
| Host HDMI | no | yes, and the same screen in a browser |
| Remote use | browser (several screens), streaming client, sound, USB of the remote machine | browser view |
| USB of the host | no | yes: wireless mouse/keyboard receiver, USB remote |
| Desktop | riced desktop following the mood | clean 10-foot TV interface following the mood |
| Software | coding, development, video editing, 3D modelling, Minecraft with shaders | Jellyfin, Dolphin, Spotify, Netflix, Prime Video, Crunchyroll, YouTube |
| Extras | | HDMI-CEC, screen-edge light to WLED (ambilight) |

The looks of both follow a shared *mood* (colours, wallpaper, motion), which a future
grethel-labs mood service will publish ([mood service design](2026-12-13-mood-service-design.md)).

## Facts measured on cn-0001 (2026-12-12/13)

- AMD Ryzen AI MAX+ 395 (16 cores, 32 threads), 121 GiB RAM; at the time of the build
  about 46 GiB were available, the local inference service held about 38 GiB of the
  61 GiB GPU memory (GTT).
- **The host's HDMI port has no CEC**: there is no `/dev/cec*` (amdgpu exposes none on
  this APU), as the owner's earlier experiments recorded. The TV on HDMI-A-1 is an LG
  (EDID `GSM`, CEC physical address 1.0.0.0).
- USB devices on the host: `248a:8208` Telink wireless receiver (keyboard + mouse),
  `4842:0001` HAOBO USB composite (remote: keyboard HID + microphone), `1d6b:a4a7`
  POROSVOC (HID + audio).
- QEMU 11.0 on the host offers the display back ends `egl-headless`, `dbus`,
  `spice-app` and a SPICE server (0.15.2). **Spike:** a VM with
  `-device virtio-vga-gl,xres=3840,yres=2160 -spice unix=on,addr=…,gl=on,rendernode=…`
  and `remote-viewer --full-screen spice+unix://…` inside `cage` on HDMI-A-1 showed the
  guest's 3840x2160 screen on the TV; the frames go from the VM to the host GPU as
  shared buffers (no video encoding).
- Ubuntu 26.04 guests have `kasmxproxy` (KasmVNC 1.5.2), the `vhci-hcd` USB/IP module,
  `openbox`, `flatpak`, `dolphin-emu` 2512 and Kodi 21.3 in the archive.
- The WLED controller of the TV (`10.60.0.10` in the owner's inventory) does not answer
  from cn-0001's management network.

## Configuration: what is new

All new keys are optional; a configuration from 0.1.0 means exactly what it meant.

```jsonc
{
  "workstations": [{
    "cores": 8,                       // vCPUs = the most the VM can use
    "reserved_cores": 2,              // NEW: weight under contention (see R1)
    "memory_mib": 24576,              // the most the VM gets
    "memory_min_mib": 8192,           // NEW: balloon floor (R2)
    "session": "desktop",             // NEW: "desktop" (Xfce) or "tv" (10-foot shell)
    "bundles": ["dev", "creative", "gaming"],   // NEW: software sets
    "mood": "cyber",                  // NEW: starting mood; `bin/service mood` changes it live
    "usb": {"host_devices": ["248a:8208"], "remote": "usbip"},   // NEW
    "tv": {"apps": ["jellyfin", "youtube", …], "jellyfin_url": "https://…"},  // NEW, session tv
    "ambilight": {"wled": "10.60.0.10", "layout": {…}},          // NEW, session tv
    "cec": {"enabled": false},        // NEW, session tv
    "browser": {"mirror_console": true, …}                        // NEW key
  }],
  "host_display": {"mode": "direct", …},  // NEW: "stream" (Moonlight, 0.1.0) or "direct"
  "openbao": {"url": "https://…:8200", "tls_ca": "/…", "token": {"ref": "file:/…"}}  // NEW
}
```

Secret references gain a third kind, `openbao:MOUNT/PATH#FIELD` (KV version 2), resolved
at run time through the `openbao` section, like `env:` and `file:`.

`examples/workstation.json` and `examples/tv.json` are the two machines; they differ only
in these settings.

## Design

### CPU and memory on Proxmox

| Setting | Proxmox option |
| --- | --- |
| `cores` | `cores` (one socket) |
| `reserved_cores` | `cpuunits = 1000 × reserved_cores` (Proxmox default is 100) |
| `memory_mib` | `memory` |
| `memory_min_mib` | `balloon` (Proxmox's auto-ballooning shrinks the VM towards it when the host is short) |

The budget check and the GPU guard count `memory_mib` (the worst case).

### GPU and the host display

`host_display.mode`:

- `stream` (0.1.0): Sunshine in the guest encodes the GPU console, Moonlight in `cage`
  shows it. Costs about 0.7 CPU core per 1080p60 stream in the guest; 4K is not smooth
  with software encoding.
- `direct` (new): the VM's virtio GPU is exported over a local SPICE socket with GL
  (`/run/workstation/spice-VMID.sock`, group `ws-kiosk`, mode 0660, no network port);
  the kiosk runs `remote-viewer --kiosk --kiosk-quit on-disconnect` in `cage` on the
  connectors. The guest's screen has the host display's resolution (`xres`/`yres`).
  Sound goes the same way (Proxmox `audio0: ich9-intel-hda,driver=spice`) to the host's
  ALSA output, i.e. the TV. No Moonlight pairing.

The host helper's `gpu` verb gets the display mode and resolution; the GPU guard
hookscript creates `/run/workstation` before the start and hands the socket to the
kiosk group after it.

### USB

- `usb.host_devices`: up to four `VID:PID`; the host helper sets `usb0..usb3:
  host=VID:PID` (Proxmox lets only root set host USB devices). Devices are hot-plugged
  into a running VM. While passed through, the host no longer sees them.
- `usb.remote: "usbip"`: devices of the remote machine reach the VM through USB/IP
  carried in the user's SSH connection (`ssh -R PORT:localhost:3240 user@vm`, PORT =
  32000 + uid % 1000, `ws-usb howto` prints it; then `ws-usb attach BUSID` in the VM).
  Encrypted and authenticated by SSH, works through NAT, with Linux `usbip` and Windows
  `usbipd-win`. Users log in with their password; SSH is opened to the browser and stream
  networks, and each user may open only their own forwarding port (`PermitListen`).

### Sound

Workstation: Sunshine streams the guest's sound to Moonlight clients (unchanged).
TV in `direct` mode: the guest's HDA device uses Proxmox's SPICE audio; remote-viewer in
the kiosk plays it through GStreamer and ALSA on the HDMI/DP output whose ELD reports a
monitor (the TV). KasmVNC sessions carry no sound (KasmVNC has no audio).

### Browser view of the console

`browser.mirror_console: true` adds one KasmVNC session that shows the GPU console
(`kasmxproxy` copies display `:0`) for the console user, over TLS with that user's
password, on the next free port. For the TV this is "the same screen in the browser".

### Sessions and software

`session: "desktop"`: Xfce as in 0.1.0, riced (below). `session: "tv"`: an Openbox
session that runs **tv-home**, a full-screen launcher page in Firefox (kiosk mode) served
by a small local helper on 127.0.0.1; tiles start native apps; the remote's Home key
(or Escape held) returns to it. Everything comes from the Ubuntu archive or Flathub:

| Bundle | Contents |
| --- | --- |
| `dev` | git, build-essential, Python, Node.js, Go, Rust, podman, neovim, VS Code (Flathub) |
| `creative` | Blender, Kdenlive, GIMP, Krita, Inkscape, OBS Studio |
| `gaming` | Prism Launcher (Minecraft, Flathub), OpenJDK 21, MangoHud, Steam is not included |
| `tv` | Firefox (Flathub, Widevine), Jellyfin Desktop (`org.jellyfin.JellyfinDesktop`, the renamed Jellyfin Media Player), Spotify, Dolphin (all Flathub) |

### Rice and mood

A mood is a small JSON document (`id`, `labels`, five colours `background`, `primary`,
`accent`, `highlight`, `foreground`, `motion.intensity`, `revision`) — the owner's
palette (40 moods) is shipped as data. The guest's `mood.py apply` turns it into:
Xfce: a generated wallpaper (SVG gradient + rings in the mood colours), a GTK accent
stylesheet, panel colours, desktop label colours, xfce4-terminal colours, a `rofi`
theme (Super+Space), xfwm4 compositing with shadows, Papirus icons, JetBrains Mono / Inter
fonts; tv-home: CSS variables
(the page re-reads the mood every few seconds). `bin/service mood --config C --set NAME`
changes the mood of the configured machines live, without restarting a session; the
wallpaper file is named by mood because Xfce reloads a wallpaper only when its path
changes.

### TV services and their quality

| Service | How | Best quality reachable here |
| --- | --- | --- |
| Jellyfin | Jellyfin Desktop (mpv), direct play | the file's own quality (decoded on the CPU; no video decoder in the virtual GPU) |
| YouTube | Firefox showing YouTube's TV interface (`youtube.com/tv`, TV user agent) | YouTube picks the quality; the browser decodes on the CPU (no video decoder in the virtual GPU); the quality reached in the lab was not measured |
| Netflix | Firefox, Widevine L3 | 720p (Netflix's limit for Linux browsers) |
| Prime Video | Firefox, Widevine L3 | SD to 720p (Amazon's limit for L3) |
| Crunchyroll | Firefox, Widevine L3 | 1080p as offered to desktop browsers |
| Spotify | official client (Flathub) | "Very high" (320 kbit/s) with Premium |
| Dolphin | Dolphin from Flathub, OpenGL/Vulkan on the virtual GPU | game-dependent |

There is no legitimate way to raise the Widevine L3 limits on a Linux PC; the
"tricks" in circulation copy L1 keys from other devices, which is DRM circumvention and
not done. The legitimate way to 4K HDR Netflix/Prime is the TV's own certified apps
(LG webOS). A tile that opens the TV's Netflix app over LG's local network API is
designed (R6), not built.

### HDMI-CEC

Not possible with cn-0001's own HDMI port. With a USB-CEC adapter (Pulse-Eight USB-CEC,
USB `2548:1002`, between cn-0001's HDMI output and the TV) passed to the TV VM through
`usb.host_devices`, `cec.enabled: true` installs libcec's tools and runs `tv-cec`, which
maps the TV remote's keys to the session and switches the TV on and to this input when
the VM starts. Without that hardware this part is untested.

### Ambilight

`ambilight` installs HyperHDR (official APT repository, signed) in the TV guest, captures
the console (X11) and sends DDP to the WLED controller. `ambilight.py configure` sets
HyperHDR up over its JSON server (TCP 19444, where a login holds for the connection;
HyperHDR 22's HTTP JSON-RPC answers `authorize` with "not implemented"); the LED layout (counts per edge,
direction, start index, bottom gap) is a setting, defaulting to the owner's 240-LED
layout. Off when the setting is absent.

### Accounts and OpenBao

Passwords of users, and later the TV accounts, can be `openbao:` references. The
streaming services keep their own sign-in (entered once on the TV); no service password
is written to the VM by this project. OpenBao layout for the owner:
`opstend/apps/workstation/<machine>/<user>` (field `password`), read by a token or AppRole
limited to that path.

## Rulings (builder's calls, with cost if wrong)

| # | Ruling | Cost if wrong |
| --- | --- | --- |
| R1 | "2 reserved" = `cpuunits` weight 1000 per reserved core, no pinning or host core isolation | under full host load the VM may get less than 2 cores; fix: add `affinity`/isolated cores, a host-wide change |
| R2 | 24 GiB max with an 8 GiB balloon floor (workstation), 8/4 GiB (TV) | ballooning can slow the guest when the host reclaims; raise the floor |
| R3 | TV on HDMI through local SPICE GL (`direct`), not Moonlight | if remote-viewer misbehaves, `mode: stream` is one setting away |
| R4 | Browser view of the TV through `kasmxproxy` | it copies the screen on the CPU; at 4K it is a view, not a second TV |
| R5 | TV shell = own launcher (tv-home) in Firefox, not Kodi | Kodi users lose its library views; Kodi can be added as a tile |
| R6 | Netflix/Prime in Firefox (720p/SD); 4K only through the TV's own apps, designed, not built | owner may prefer the webOS tile first |
| R7 | Remote USB through USB/IP in SSH; SPICE usbredir not offered (Venus VMs have no Proxmox SPICE) | clients without usbip tools need them installed |
| R8 | CEC needs a USB-CEC adapter; nothing bought | until then no TV remote → VM and no TV switching |
| R9 | Mood palette = the owner's 40 moods; wallpapers generated, not the 51 MB photo set | the photos can be added as a wallpaper directory setting |
| R11 | Two configurations share one host: a configuration without `host_display` turns off only a kiosk that shows one of its own workstations | a stale kiosk of a removed configuration stays on until that configuration (or `destroy`) turns it off |
| R12 | Guests take the Proxmox node's time zone unless `defaults.timezone` is set | a host in UTC gives UTC clocks; set `defaults.timezone` |
| R13 | USB/IP users log in over SSH with their password (key login optional) | password SSH from the browser/stream networks; restrict those networks, or use keys and turn password login off by hand |
| R10 | VMs stay on the lab bridge `vmbr9400` (10.94.0.0/24), replacing the lab VMs 9485/9486 | to use them from the LAN they need an address on `vmbr0` (owner decision) |
