# Service contract

`./bin/service OPERATION --config PATH [--format human|json] [--only NAME] [--yes] [--set MOOD]`
(`restore` also takes `--point`, `--what`, `--beside`, `--undo`, `--without-safety-point`; `backup` takes `--scheduled` or `--due`; `check` takes `--restore-test` and `--point`)

| Operation | What it does | Exit code |
| --- | --- | --- |
| `validate` | checks the configuration ([schema](../config/schema.json) plus the rules in `workstation/config.py`); opens no connection | 0 valid, 2 invalid |
| `plan` | reads Proxmox and the host, prints the steps `apply` would take and any problem (GPU memory budget, a VM with the configured VMID that is not tagged `workstation`); changes nothing. A difference in the VM's interfaces (`net<i>`, `ipconfig<i>`, `nameserver`) is the step `set_network`, which lists every interface it adds, changes or removes. A setup step of a running VM also says which sessions it ends, see [below](#what-ends-a-session) | 0, 1 when blocked |
| `apply` | carries out the plan in order, stops at the first failure; refuses to start when the plan has a problem; safe to repeat | 0, 1 |
| `status` | VM state, GPU profile, renderer and Vulkan device seen in the guest, browser session URLs and certificate fingerprints, the guest's addresses per interface (`addresses`), Sunshine, kiosk | 0, 1 |
| `health` | like `status`, and judges it: OpenGL on virgl, Vulkan on Venus (venus profile), every browser session answering TLS, Sunshine running, kiosk showing the configured workstation, the [egress block](egress.md) in place | 0 healthy, 1 unhealthy |
| `mood` | `--set MOOD` shows a mood of [`guest/moods.json`](../guest/moods.json) now on every running workstation (wallpaper, colours, TV launcher); a stopped VM is skipped; the next `apply` keeps it until the configured `mood` changes. An unknown mood is refused before any connection | 0, 1, 2 unknown mood |
| `console` | `--set USER` gives the GPU console to USER now on every running workstation that lists them (`console_users`, or as console user); the current console session ends, browser sessions keep running; Sunshine's pairing stays (shared state), so Moonlight need not pair again. With `one_desktop` the switch is refused while the current holder [streams with Moonlight](#who-is-streaming) (exit 1) unless `--force`; the old session gets 10 s to close its apps. `apply` keeps the person who holds the console. A user no workstation lists is refused before any connection | 0, 1, 2 |
| `moonlight` | `--only NAME` plus one of `--list` (paired clients, console holder, whether the holder has a console session and Sunshine runs, the guest's addresses; answers while Sunshine is down), `--pair NAME` (accepts the pending Moonlight pairing as NAME; the four-digit PIN comes on stdin, never as an argument) or `--unpair NAME`. Plain errors: `Sunshine is not running: console has no session`, `no pending pairing: start pairing in Moonlight first`. `status` and `health` report `console: no session` and `sunshine: down` | 0, 1 failed, 2 bad arguments |
| `restarts` | lists what an update left waiting for a restart in every running workstation (unit, since when, whether a security update, and whether the VM waits for a reboot); `--only NAME --now` restarts it at once, whoever is connected ([Updates](#updates)) | 0, 1 failed, 2 `--now` without `--only` |
| `destroy` | turns off a kiosk showing the VM, stops and deletes the VM with its disks; needs `--yes`; refuses a VM not tagged `workstation` | 0, 1, 2 without `--yes` |
| `backup --dry-run` | what a backup of the data disks would take and leave out, and why ([backup](backup.md)): sums per person, public names of what can be loaded again, chosen paths and unknown folders over 5 GiB. Reads only; needs the VM running. No backup is made | 0, 1 if a VM is not running |
| `backup --create-repository` | makes the restic repository of `backup.repository`, and its password in OpenBao when none is kept ([backup](backup.md)); never overwrites either | 0, 1 failed, 2 none configured |
| `backup` | makes a backup point of every workstation with a repository ([backup](backup.md)); per workstation `result` `complete` or `incomplete`, the point, files, bytes, unreadable files | 0 all complete, 1 failed or incomplete, 2 none configured |
| `points` | the backup points in the repository, per workstation, each with `complete`, and `tested` after a passed restore test; the workstation VM may be off or gone | 0, 1 failed, 2 none configured |
| `restore` | `--only NAME --what all\|user:NAME\|project:NAME\|path:/...` puts it back from a backup point (`--point latest\|YYYY-MM-DD\|ID`) into the running VM ([backup](backup.md)); what is there now is renamed, never overwritten. Needs `--yes`, except with `--beside`, which only adds a copy beside today's version. `--only NAME --undo` swaps the last restore back | 0, 1 failed, 2 bad arguments |
| `retention` | lists which backup points the [rules](backup.md#which-points-stay) keep and why; removes the others only with `--yes` | 0, 1 refused or failed, 2 none configured |
| `check` | `restic check` of each repository, reading one twelfth of the data ([backup](backup.md#the-check-of-the-repository)) | 0, 1 damaged or not checked, 2 none configured |
| `upgrade` | not implemented | 3 |

Exit code 2 also means an invalid configuration or an unknown `--only` name; 4 is reserved
for `unsupported`. `--only NAME` limits an operation to one workstation; the kiosk is in
scope only when it shows that workstation. A configuration without `host_display` turns off
only a kiosk that shows one of its own workstations, so two configurations (a workstation
and a TV) can share one host. With `--format json` every operation prints
one JSON object. No output contains a resolved secret.

`set_network` shuts a running VM down, writes the interface options (a rewritten interface
keeps its MAC unless one is configured; removed ones are deleted with Proxmox's `delete`),
starts the VM again and forgets the guest's SSH host key: cloud-init sees changed data as a
new instance, applies the network at that boot and makes new host keys, which the next SSH
connection trusts on first use, as after `create_vm`. A stopped VM is changed without a
restart and then started by `start_vm`. Nothing else is changed by this step, and like every
step it touches only VMs tagged `workstation` with the configuration's own VMIDs.

## Crash dumps

The guest collects none (`crash_dumps: false`, the default): a dump of a process with the GPU memory window
mapped once ran a guest out of memory. After a crash there is then no report in `/var/crash` and no core file,
so the crash cannot be analysed afterwards; the journal still says which program ended by which signal.
`crash_dumps: true` turns the guest's crash collector (apport) on again.

## What ends a session

`plan` shows at the setup step of a running VM what `apply` would end: the session at the screen, each
browser desktop by user, a short drop of browser connections, a short interruption of the network (two or more
network cards), or nothing. A step that restarts the VM says that it
ends every session.

To find out, `plan` copies the guest program into the VM and runs its setup there with writing switched off, on a
read-only system (`systemd-run`, `ProtectSystem=strict`). The guest gets the same document as `apply` sends,
passwords included, over SSH standard input. Nothing is installed, written or restarted outside the program's own
folder.

It says "cannot be predicted" when the VM does not answer, a configured volume is not set up yet, or the setup
would do something the preview does not know. It does not cover package upgrades, or what a person or program in
the VM does meanwhile.

## Who is streaming

A console switch, the phone format, a scheduled backup and the nightly restarts wait while someone streams with
Moonlight. That is: a client is connected, or lost its connection less than 10 minutes ago. An app left running in
Moonlight after disconnecting does not count after that, and is not quit by the service. If the guest cannot tell,
it counts as streaming.

## Network changes

A changed `interfaces` list makes cloud-init take the VM for new. The guest keeps its SSH host keys then and
the VM has `ciupgrade` off, so nothing is upgraded at that start; `plan` shows this as a step of its own for a
VM set up before, and applying it restarts nothing. If a key is ever not the trusted one, the service says so
and takes over nothing.

## Updates

The guest installs security updates by itself. An update does not restart a browser desktop, the
sign-in gate or the network name service: that would end what people have open. They are noted as
waiting instead, and a timer in the guest restarts them:

- the gate and the name service at night (02:00 to 06:00 guest time) while nobody is connected,
- a browser or console desktop at night while nobody is connected, it has no open window and no
  `tmux` or `screen` runs for that person,
- with `restart_force_days: N` also a desktop that has something open, once it has waited N days
  (default 0: never).

What waits shows in `status`; `health` names a security update at once and any other after a day.
The person at a waiting desktop is told once a day. A new kernel is only reported: the VM is never
rebooted by itself.
