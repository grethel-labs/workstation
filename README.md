<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/logo-dark.svg">
    <img src="assets/brand/logo-light.svg" alt="workstation by Grethel Labs" width="399">
  </picture>
</p>

<p align="center"><b>Linux workstation VMs on Proxmox VE with GPU-accelerated desktops, in the browser and on the host's monitor.</b></p>

A workstation is an Ubuntu VM whose desktop is drawn by the host's GPU while the host keeps
that GPU for itself (no passthrough): OpenGL through virgl, Vulkan through Venus. Users
open their own desktop in a browser (KasmVNC over HTTPS); one user's GPU console is
streamed with Sunshine and can be shown full screen on the host's HDMI/DP port by a
Moonlight kiosk. `bin/service` plans and applies all of it from one JSON configuration.

**Status: preview.** Tested on one Proxmox VE 9.2 host with an AMD Radeon 8060S; see the
[acceptance run](docs/operations/acceptance.md), including what was not tested. First
release: 0.1.0.

[Remote access (German)](docs/operations/fernzugriff.md) · [Service contract](docs/contract.md) · [Closing targets to desktop users](docs/egress.md) · [Host setup](docs/operations/host-setup.md) · [Acceptance run](docs/operations/acceptance.md) · [Design](docs/superpowers/specs/2026-12-12-gpu-workstation-design.md) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)

## What it is for

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/purpose-dark.svg">
  <img src="docs/diagrams/purpose-light.svg" alt="On a Proxmox VE host that keeps its GPU, a Linux workstation VM has browser sessions (KasmVNC, reached over HTTPS) and a GPU console that Sunshine streams to a Moonlight kiosk on the host's HDMI/DP port; both render 3D through virglrenderer on the host GPU.">
</picture>

| Need | How |
| --- | --- |
| A desktop in the browser, one per user, several users at once | KasmVNC per user, HTTPS on its own port, GPU OpenGL; Vulkan on `venus` |
| Several screens with many windows | in a browser session, each extra browser window adds a screen to the desktop (one per monitor, each can be full screen); the GPU console has one screen |
| Games and 3D | the GPU console: Xorg on the virtio GPU, Vulkan (Venus) and OpenGL (virgl); measured: SuperTuxKart 1080p at about 118 FPS |
| The host's HDMI/DP port, selectable | `host_display`: connectors, resolution and frame rate; the kiosk reconnects by itself |
| The host keeps its GPU | virglrenderer on the host; a guard refuses VM starts that would exhaust GPU memory (GTT) |

### Two machines from settings: a workstation and a TV

The same code builds very different machines; only the configuration differs
([examples/workstation.json](examples/workstation.json), [examples/tv.json](examples/tv.json)):

| | Workstation | TV |
| --- | --- | --- |
| CPU, memory | 8 cores, 2 of them weighted first (`reserved_cores`), 24 GiB, at least 8 GiB (`memory_min_mib`) | 4 cores (2 reserved), 8 GiB, at least 4 GiB |
| GPU | `venus`, 8 GiB GPU memory | `venus`, 2 GiB |
| Screen | browser sessions (several screens each) and the streamed console | the VM's own screen on the host's HDMI at 4K over local SPICE GL (`host_display.mode: direct`), and the same screen in the browser (`browser.mirror_console`); behind a sign-in such as authentik, each person gets their own session without a second password (`browser.sign_in`, see SECURITY.md) |
| Software | `apps`: Chrome (managed bookmarks), Discord, VS Code, Minecraft and your own apps with setup steps, see [docs/apps.md](docs/apps.md); `bundles`: `dev` (VS Code, toolchains), `creative` (Blender, Kdenlive, GIMP, Krita, Inkscape, OBS, Audacity), `gaming` (Prism Launcher for Minecraft, Java, MangoHud) | `session: tv`: a full-screen launcher for Jellyfin, YouTube (TV interface), Netflix, Prime Video, Crunchyroll, Spotify, Dolphin |
| USB | the user's own devices over USB/IP inside SSH (`usb.remote: usbip`, `ws-usb`) | host USB devices (keyboard receiver, remote) passed to the VM (`usb.host_devices`) |
| Network | `interfaces`: management (static, used by the service) on one bridge, the LAN by DHCP on another | the same |
| Sound | Sunshine/Moonlight | SPICE to the TV's HDMI input |
| Look | `mood` from the palette in [guest/moods.json](guest/moods.json): wallpaper, colours, icons, fonts | the launcher follows the `mood`; `ambilight` drives a WLED strip from the screen edges (HyperHDR, DDP) |

A desktop theme is a validated `desktop` block per user (and as a workstation default); every part is switchable:

```json
"desktop": {
  "theme": "retro-space",
  "wallpaper": {"scene": "city", "animated": true, "fps": 4},
  "widgets": ["clock", "sysinfo", "visualizer", "bonsai"],
  "greeting": {"ascii": true, "sysinfo": true},
  "dock": {"apps": null},
  "system_theme": true,
  "editor": true
}
```

- `wallpaper`: pixel-art scene `city` (skyline, ringed planet; blinking windows, a train, a flying ship, shooting stars,
  drifting stars) or `space`; `animated: false` leaves it still; `false` keeps the wallpaper as it is.
- `widgets`: `clock`, `sysinfo`, `visualizer` (reacts to the sound played in the session) and `bonsai` (cbonsai in a small frameless terminal).
- `greeting`: what a new terminal shows (themed ASCII art, with `sysinfo` also fastfetch); a marked block in `~/.bashrc`.
- `dock`: exactly these launchers (plus the dock launchers of the user's apps), so no browser appears twice; `false` leaves the dock alone.
- `system_theme`: GTK 2/3/4, Thunar and the other system apps, terminal colours, launcher; notifications and the panel follow the GTK style.
- `editor`: a VS Code colour theme in the palette of the theme (an extension in the Flatpak VS Code directory, generated), plus pixel icons for VS Code and Minecraft (Prism Launcher) in the icon theme. VS Code's `settings.json` (theme, Terminus font) is written only when the user has none; a file of the user is never replaced. VS Code opens a folder in Restricted Mode first and keeps extensions (also this theme) off there: click `Trust` once in VS Code (`Manage` in the yellow bar), restart it, and the theme is on.
- Icons: every app declares its icon names (`icons` in the catalogue, optional `icons` of a custom app, default the name of its dock desktop file). The theme draws its own icon under these names; an app without a sprite gets a generated tile with its initial in the theme colours, so no foreign icon stays in the dock. The panel's menu, volume, network and show-desktop icons are themed too.
- On a console user the login and lock screen (the lightdm greeter) follow the theme.
- Unknown keys or values are refused with the path of the mistake. Without `desktop` nothing changes. The older `theme`/`animated` of a user still work.
- What the theme wrote is listed in `~/.local/share/workstation/theme-owned.json`; switching a part or the whole theme off removes exactly
  those files (unless you changed them) and the managed block in `.bashrc`.

Themes are data: a directory `guest/themes/<name>/theme.json` (palette, font, sprites, scenes, widgets, logo) plus the shared engine
in `guest/themes/`. All art is generated (MIT); the only outside part is the font Terminus (SIL OFL 1.1, apt `fonts-terminus`);
other icons come from Papirus-Dark (GPL-3.0). Cost over the browser stream: about 55 KB/s and 1-2 % of a core with scene and widgets
animated, nothing when still. A user with a theme does not get the mood (the mood option can build on this later, see #11).

`bin/service mood --set ID` changes the mood of running machines at once. Passwords can
come from OpenBao (`openbao:MOUNT/PATH#FIELD`). Two configurations can share one host;
the one with `host_display` owns the host's monitor. What was tested, and what not:
[acceptance run 2026-12-13](docs/operations/acceptance.md#2026-12-13-workstation-and-tv-profiles).
Streaming quality is limited by the services' DRM on Linux (Netflix 720p, Prime Video
SD to 720p, Widevine L3); see the [design](docs/superpowers/specs/2026-12-13-workstation-and-tv-profiles-design.md#tv-services-and-their-quality).

`console_users` lets several users hold the GPU console one at a time (`bin/service console --set USER`); `follow_console` gives each a "Desktop (NAME)" entry in Moonlight that hands the console over; `one_desktop` makes browser and Moonlight the same desktop, the latest login wins, and a running stream is guarded (`console --force` overrides) ([guide, German](docs/operations/fernzugriff.md)).

`browser.phone` (`controls` default, `format`, `off`) sets what the browser desktop does on a phone; with
`format` the desktop itself takes the phone's shape (see [fernzugriff](docs/operations/fernzugriff.md)).

`browser.quality` (`off`, `lan`, `wan` default, `mobile`) sets the browser stream's frame rate and
H.264 quality and installs the FFmpeg libraries KasmVNC needs for H.264; measured: 4 to 26 fps on a
weak link ([guide, German](docs/operations/fernzugriff.md)).

A workstation has one or more network `interfaces` (up to 8): each on a bridge, optionally
with a VLAN tag and a fixed MAC, by DHCP or with a static address, and at most one with the
default gateway. The first is the management interface: it is static, and the service
reaches the guest, shows browser URLs and points the kiosk at its address. Adding or
removing an interface on an existing VM is one planned step (`set_network`) that restarts a
running VM, because cloud-init sets the addresses at boot. The older single `network` block
on `defaults.bridge` still works and means one interface. `status` lists the addresses the
guest holds on each interface, such as the one the LAN's DHCP gave it.
A request is answered through the card it came in on: each card with a gateway also gets that
gateway as the way out for what carries its address, so a client behind the second card's router
can connect. What the guest starts by itself takes the default route, except to the networks
listed in an interface's `routes`, such as `"routes": ["10.60.0.0/16"]` on the LAN card: those
go through that card's gateway, also when its address comes by DHCP. The routers on the way
must allow it; changing the list needs no restart.
[Design](docs/superpowers/specs/2026-12-13-multiple-interfaces-design.md).

GPU profiles: `virgl` (OpenGL; Vulkan falls back to the CPU) and `venus` (adds Vulkan; needs
the host channel and reserves GPU memory). Why these transports and not RDP, Guacamole or
NoMachine: see [Transports compared](docs/superpowers/specs/2026-12-12-gpu-workstation-design.md#transports-compared-2026-12-12).

## What exists

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/repository-dark.svg">
  <img src="docs/diagrams/repository-light.svg" alt="bin/service reads the configuration and uses the workstation package, which talks to Proxmox with an API token, to the host helper over SSH with a forced command, and to the guest provisioner over SSH as wsadmin; tests cover the package.">
</picture>

## In an OpsTend fleet

There is no OpsTend adapter. Run `bin/service` yourself.

## Run it

Python 3.10+, no dependencies. Prepare the host once ([host setup](docs/operations/host-setup.md)),
write a configuration like [examples/config.json](examples/config.json) (secrets only as
`env:`, `file:` or `openbao:` references), then:

```sh
./bin/service validate --config my.json
./bin/service plan     --config my.json
./bin/service apply    --config my.json
./bin/service status   --config my.json      # browser URLs and certificate fingerprints
./bin/service health   --config my.json
./bin/service mood     --config my.json --set ocean   # any id of guest/moods.json
./bin/service destroy  --config my.json --only ws-office --yes
```

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/diagrams/service-contract-dark.svg">
  <img src="docs/diagrams/service-contract-light.svg" alt="validate checks without a connection; plan changes nothing; apply runs the plan and is safe to repeat; status and health report VMs, GPU, sessions and kiosk; destroy needs --yes; backup makes a point in the repository, points lists them restore puts one back, keeping what is there, retention removes old ones only with --yes and check verifies the repository; upgrade answers not_implemented with exit code 3; an invalid configuration gives exit code 2.">
</picture>

Every operation and exit code: [service contract](docs/contract.md).

## Security

- Secrets come from `env:`, `file:` or `openbao:` references at run time; they reach the guest on stdin,
  never as arguments, in cloud-init or in logs, and no output prints them. Two short-lived
  values are arguments: Sunshine's generated admin password, set once before any user has
  a session, and the four-digit kiosk pairing PIN on the host (Moonlight takes it only so).
- Proxmox: an API token, TLS verified against a pinned fingerprint or CA. Root work on the
  host goes through one key that may run only `workstation-host`, which accepts a fixed set
  of checked verbs and logs every call.
- Guest firewall (nftables, default drop): SSH from the provisioning network, each browser
  port and Sunshine's stream ports only from the networks you list; Sunshine's admin UI is
  never opened. Browser sessions require TLS and the user's password. The rules match
  source networks on every interface; with several interfaces a reverse-path check drops a
  packet whose source address is not routed back through the interface it came in on, so a
  LAN host cannot pose as the management network.
- The GPU console logs in automatically. While it is streamed (`stream.enabled`) it never
  locks, because a lock turns the stream black: whoever sees the host's monitor or holds a
  paired Moonlight client uses that desktop. Put it on a display you control, or turn the
  stream off and the console locks as usual. Details and reporting: [SECURITY.md](SECURITY.md).

## Data volumes

`volumes` and `workspace` give a workstation a persistent `/home` and a shared, group-writable
`/workspace` (with git projects) on their own disks, kept across a rebuild of the VM:
[docs/volumes.md](docs/volumes.md).

## Tests

```sh
python3 -m unittest discover -s tests
```

Configuration, planner, apply and CLI against in-memory fakes; the Proxmox client against a
local HTTPS server; the host helper, the GPU guard and the guest provisioner in dry-run
roots; the guest firewall in throwaway network namespaces where `nft` and unprivileged user
namespaces exist (skipped elsewhere); the diagrams against their sources. CI runs them on every push and pull request.
CI also looks up in the pinned KasmVNC package every name of its web client that the phone controls use
(`WS_KASM_DEB=/path/to/the.deb` runs that locally).

## Diagrams

PlantUML in [`docs/diagrams/`](docs/diagrams/), drawn with
[excaliplant](https://github.com/grethel-labs/excaliplant) in the Grethel Labs light and
dark themes. After changing a source, run `scripts/render-diagrams.sh` (Node.js 20+) and
commit the result.

## Related

[directory](https://github.com/grethel-labs/directory) · [gateway](https://github.com/grethel-labs/gateway) · [OpsTend](https://github.com/grethel-labs/opstend). No integration with them is implemented here.

Upstream software installed by this service keeps its own licence: KasmVNC (GPL-2.0),
Sunshine (GPL-3.0), Moonlight (GPL-3.0), cage (MIT), virglrenderer (MIT), virt-viewer
(GPL-2.0), HyperHDR (MIT), and the Flathub and Ubuntu packages of the bundles. Pinned
downloads are checked by SHA-256 before use.

## License

Own code: [Apache-2.0](LICENSE) ([decision](docs/adr/0001-license.md)); upstream licences
and brand rights stay separate. Logo: [docs/branding.md](docs/branding.md).

> **AI assistance notice:** created with substantial AI assistance. Review it before
> relying on it; it is not production-ready.
