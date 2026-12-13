# Lab acceptance run, 2026-12-12

**Host:** one Proxmox VE 9.2.2 node (QEMU 11.0, Debian 13) with an AMD Radeon 8060S
(gfx1151, 4 GiB VRAM, about 61 GiB GTT), a monitor on HDMI-A-1. The host keeps the GPU
for itself: no passthrough, the host console and other GPU users kept running.

**Guests:** Ubuntu 26.04 cloud image, two workstations from one configuration:

| Workstation | GPU profile | Users |
| --- | --- | --- |
| `ws-games` (8 cores, 8 GiB) | `venus`, 4096 MiB GPU memory | `anna` (GPU console), `ben` (browser) |
| `ws-office` (4 cores, 6 GiB) | `virgl` | `carla` (browser) |

`host_display` showed `ws-games` on HDMI-A-1 at 1920x1080@60.

## How it was driven

`bin/service`'s code (`workstation.cli.main`) ran on the host. The host channel was the
real one: SSH with a key limited to `workstation-host` by a forced command. The guests were
reached over SSH as `wsadmin`, as in production.

**The Proxmox API path came last.** Most of the run drove VM creation, start, stop and
destroy through a lab-only stand-in that makes the same changes with `qm` as root (kept
outside the repository). After the fixes, the API user, role and token from
[host setup](host-setup.md) were created and `bin/service` was run unchanged against the
API: `plan` and `status` read the VMs; `destroy --only ws-office` deleted the VM, and
`apply --only ws-office` built it again from the cloud image in 185 s (Proxmox lists the
token `workstation@pve!service` as the creator; the host helper set the guard
hookscript); `health` was healthy and a second `apply` changed only the idempotent guest
provisioning. The first attempt failed because the cloud image was not in the `import`
storage, as host setup requires.

## Results

| Check | Result |
| --- | --- |
| `validate`, `plan` on an empty host | the plan listed host preparation, two VMs, provisioning and the kiosk |
| `apply` from nothing | passed after the fixes below; after `destroy`, a fresh run of `ws-office` passed in one go (233 s) once fix 11 was in |
| `apply` again | only the idempotent guest provisioning ran; no VM or kiosk change |
| `status`, `health` | healthy; renderer, Vulkan device, browser URLs and certificate fingerprints shown |
| OpenGL in the guests | `virgl (AMD Radeon Graphics (radeonsi, gfx1151 ...))`, OpenGL 4.6 core, in the GPU console and in browser sessions |
| Vulkan, profile `venus` | `Virtio-GPU Venus (AMD Radeon Graphics (RADV GFX1151))` in the GPU console and in a browser session; `vkcube` rendered |
| Vulkan, profile `virgl` | llvmpipe (CPU), as designed |
| Browser session | `https://10.94.0.85:8443/`: certificate fingerprint equal to the one `status` printed; right password 200, wrong password 401, plain HTTP no answer; desktop resized to the browser window |
| Two screens in the browser | a second browser window opened from KasmVNC's display menu extended `ben`'s desktop to 1600x900 + 1280x800; `glxgears` (GPU OpenGL) placed on the second screen showed there, the panel stayed on the first; the same after closing and reopening both windows |
| Host HDMI kiosk | the GPU console of `ws-games` on HDMI-A-1, 1920x1080@60, H.264 decoded with VAAPI on the host GPU |
| 3D on the kiosk | `vkcube` (Venus) and `glxgears` (virgl, 60 FPS vsync) side by side; SuperTuxKart 1.4 at 1920x1080 full screen with 6 karts: **117.6 FPS** average over 61 s (OpenGL 4.6, virgl) |
| Kiosk recovery | after a console restart and after a VM reboot the kiosk reconnected by itself within about 11 s |
| Kiosk off and on | without `host_display`, `apply` stopped the kiosk and the host console returned on tty1; with it again, `apply` paired again and Sunshine held exactly one kiosk client |
| GPU guard | with a GTT margin larger than the free GTT, Proxmox refused to start the `venus` VM with the guard's message; with the normal margin it started |
| Guest firewall | from the allowed network SSH, 8443 and Sunshine's stream ports answered; Sunshine's admin port 47990 did not |
| `destroy` | without `--yes` refused (exit 2); with `--yes` the VM and its disks were removed, the kiosk of the other workstation kept running |

## Found in this run and fixed (each with a test)

1. Nothing called the helper's `prepare`; `facts` now reports `prepared` and the plan
   starts with it.
2. Proxmox's cloud-init data uses a deprecated key, so `cloud-init status --wait` exits 2;
   that now counts as ready.
3. `~/.vnc` was created by root, so KasmVNC could not start.
4. Browser sessions were started twice in a row.
5. lightdm was only enabled, so the GPU console came up at the next boot only.
6. Sunshine's user unit is `app-dev.lizardbyte.app.Sunshine.service`;
   `sunshine.service` exists only as an alias of an enabled unit.
7. `moonlight pair` stays open after pairing; pairing is now read from Moonlight's
   stored server certificate.
8. Sunshine refuses a client certificate it holds twice; the kiosk's earlier Sunshine
   clients are now removed before it pairs again.
9. After ten idle minutes light-locker locked the console and lightdm moved to another VT:
   the stream turned black. The console no longer locks or blanks and uses the kiosk's
   resolution.
10. Moonlight waited for a click after a dropped connection; the kiosk session now ends
    and systemd starts a new one.
11. After `destroy` and a new `apply` at the same address, SSH refused the new VM's host
    key and `apply` waited without saying why. Creating a VM now forgets the old key; a
    changed key found otherwise stops at once with a message.
12. The guest's firewall file flushed every nftables table; it now replaces only its own.
13. With a second browser screen, Xfce's display daemon asked how to arrange it and saved
    a profile that switched the first screen off at the next connect. Xfce now leaves the
    screen layout to the session.

## Found by the code review and fixed (each with a test)

1. A guest user could replace a directory in their home with a link (for example
   `~/.vnc` to `/etc`); the next `apply`, running as root, wrote and changed ownership
   through it. Files in a home are now written and removed without following links.
   *Live:* with `carla`'s `~/.vnc` linked to a root-owned directory, `apply` stopped with
   "refusing to use /home/carla/.vnc: it is a symbolic link", and the directory stayed
   root-owned and empty.
2. Every `apply` restarted every browser session, ending logged-in desktops. A session
   restarts only when something it uses changed. *Live:* two `apply` runs in a row left
   `ben`'s session running (same start time); a changed password worked at once without a
   restart.
3. The kiosk pairing PIN went to the guest as an argument (visible in `ps`) and the newest
   waiting pairing was accepted. The PIN now goes on stdin and a pairing is accepted only
   when exactly one is waiting. *Live:* kiosk off and on again: paired, one Sunshine client
   `kiosk-cn-0001`, the guest's log shows the command without the PIN.
4. Without the host channel a drifted `virgl` VM was shut down and left off; the GPU
   setting now goes through Proxmox's `vga` option (tested against fakes only).
5. `--only` dropped host preparation; it now drops only kiosk steps.
6. `host-setup.md` did not install `kiosk-session`; a test now checks the install list.
7. The console screen lock was off everywhere; it is given up only while the console is
   streamed.

## Not tested

- A second Moonlight client watching the same console as the kiosk (Sunshine
  `channels = 2` is configured).
- Windows games through Wine/DXVK.
- Sound and gamepads through the kiosk (Sunshine streams audio; nothing was listened to or plugged in).
- Several GPU console screens. A lab spike with `screens: 2` (`max_outputs=2`) showed the
  second virtio head as disconnected; X could be forced to span both heads, but Sunshine
  streamed only the first, and the lab host has one monitor. `validate` now refuses
  `screens` > 1.
- The `virgl` profile without a host channel.

---

# 2026-12-13: workstation and TV profiles

**Host:** the same Proxmox VE 9.2.2 node (AMD Ryzen AI MAX+ 395, Radeon 8060S, 121 GiB
RAM; other lab VMs and GPU containers were running). An LG TV on HDMI-A-1 at 3840x2160.

**Configurations:** the two example files with lab addresses, one host:

| | Workstation `ws-main` (VMID 9485) | TV `ws-tv` (VMID 9486) |
| --- | --- | --- |
| Settings | 8 cores, `reserved_cores` 2, 24 GiB, `memory_min_mib` 8192, `venus` 8 GiB, bundles `dev`, `creative`, `gaming`, mood `cyber`, `usb.remote: usbip`, browser + stream | 4 cores, 2 reserved, 8 GiB / 4 GiB, `venus` 2 GiB, `session: tv`, all seven apps, `usb.host_devices` `248a:8208`, `4842:0001`, `ambilight`, `browser.mirror_console`, `host_display` direct 3840x2160 |
| Proxmox result | `cores: 8`, `cpuunits: 2000`, `memory: 24576`, `balloon: 8192` | `cores: 4`, `cpuunits: 2000`, `memory: 8192`, `balloon: 4096`, `usb0/usb1: host=…`, `vga: none`, SPICE GL args, `audio0: …,driver=spice` |

The earlier lab VMs 9485 (`ws-games`) and 9486 (`ws-office`) were removed with
`bin/service destroy`. `bin/service` ran unchanged against the Proxmox API with the token
from host setup; the TV user's password was read from OpenBao (a dev OpenBao container
with KV v2 mount `opstend`, AppRole limited to `opstend/apps/workstation/*`, TLS against
its CA).

## Results

| Check | Result |
| --- | --- |
| Workstation `apply` from nothing | passed first time; `health` healthy: OpenGL virgl (radeonsi), Vulkan Venus (RADV GFX1151), Sunshine, browser session |
| TV `apply` from nothing | passed after fix 1; `health` healthy, kiosk `direct` on HDMI-A-1 |
| Both configurations on one host | `plan` of each lists only its own guest step; applying the workstation leaves the TV on the HDMI port (fix 2) |
| TV on the HDMI port | host screenshot (grim): the launcher at 3840x2160 with clock, mood and seven tiles |
| TV in the browser | KasmVNC as `tv` with the OpenBao password: the same screen, scaled (`?resize=scale`, fix 7) |
| Host USB in the TV | `lsusb` in the guest shows `248a:8208` and `4842:0001` |
| Remote USB (USB/IP in SSH) | from another Linux machine on the lab network (the TV guest acting as client): `usbipd`, `ssh -R 32002:localhost:3240 ben@ws-main` with password, `ws-usb list`, `ws-usb attach 9-2`: the device appeared in `ws-main`'s `lsusb`; a forward to another port was refused (`PermitListen`); detached |
| Sound of the TV | while a video played, the guest's HDA stream ran and the host's HDMI 1 PCM (the LG TV's ELD) ran at 48 kHz S16 stereo (fix 6); nobody listened |
| Apps on the TV | launched from the launcher: YouTube's TV interface played a video as guest; Crunchyroll and Netflix pages at twice the size (fix 8); Jellyfin Desktop showed its server dialog, Spotify its login, Dolphin its window (fix 9); Firefox downloaded the Widevine CDM 4.10.3112.0 and a DRM test page detected Widevine |
| Ambilight | HyperHDR sent DDP (240 pixels, 720 bytes) to a stand-in WLED receiver on the lab bridge; the average colour followed the screen (launcher teal → sunset brown → video green) (fix 3) |
| Mood | `bin/service mood --set sunset` changed the TV launcher; `--set it_nerd` and back to `cyber` changed `ben`'s browser desktop (wallpaper, colours, desktop labels) without a new login (fixes 4, 5) |
| Time zone | guests use the host's time zone (Europe/Berlin) (fix 10) |
| Creative apps | Blender 5.0.1 rendered the default scene with EEVEE in 4.6 s on the console; Kdenlive 25.12.3, GIMP, Krita, Inkscape, OBS, Audacity installed; VS Code and Prism Launcher from Flathub |

## Fixes found by this run

1. apt ignored HyperHDR's armored key stored as `.gpg`; it is stored as `.asc`.
2. A configuration without `host_display` turned off any kiosk; now only one showing its own workstation.
3. HyperHDR 22 refuses `authorize` on its HTTP JSON-RPC; `ambilight.py` uses the TCP JSON server, where the login holds for the connection.
4. Xfce kept the old wallpaper because the path did not change; the file is named by mood.
5. Desktop icon labels were dark on dark wallpapers; xfdesktop's own label colours follow the mood.
6. remote-viewer had no GStreamer audio elements and ALSA's default was not the TV; helper 0.3.2 installs `gstreamer1.0-plugins-base`/`-good`, and the kiosk picks the HDMI PCM with a monitor.
7. The browser mirror stopped when the console restarted and showed a cropped corner of the 4K screen; it restarts with the console, keeps the console's size and opens scaled.
8. Web apps were tiny at 4K; Firefox profiles get `layout.css.devPixelsPerPx` from the screen width.
9. Flathub renamed Jellyfin Media Player to `org.jellyfin.JellyfinDesktop`; native apps get the TV's scale.
10. The TV clock showed UTC; guests take `defaults.timezone` or the Proxmox node's time zone.
11. USB/IP users could not log in over SSH (only the provisioning network, no passwords); with `usb.remote: usbip` SSH is open to the browser and stream networks with password login and one forwarding port per user.

## Not tested

- Netflix, Prime Video, Crunchyroll, Spotify and Jellyfin playback with accounts or a
  server (no accounts or Jellyfin server in the lab); the quality each reaches. The
  YouTube resolution chosen was not measured.
- Minecraft (needs an account), Minecraft shaders, games in Dolphin (no games).
- A real WLED controller: the owner's controller is not reachable from the lab host.
- HDMI-CEC: cn-0001's HDMI port has no CEC device; a USB-CEC adapter is not available.
- The TV's remote and keyboard receiver were passed to the VM but no key was pressed.
- USB/IP from Windows (`usbipd-win`); USB/IP for the console user.
- The workstation's Moonlight stream with a client after this change; several browser
  screens were tested in the 0.1.0 run, not again.
- The owner's real OpenBao (OpsTend); only a dev OpenBao with the same layout.
- A reboot of the host with both VMs.
