# Several network interfaces per workstation — design

Date: 2026-12-13. Status: decided by the builder from the owner's question "Kannst du nicht
mehrere Netzwerkinterfaces unterstützen?" (the owner was not available for questions);
every call is listed under *Rulings* with what it costs if it is wrong.

## Intent

A workstation VM sits on exactly one bridge today (`net0: virtio,bridge=<defaults.bridge>`,
one `network` block with `ip`, `gateway`, `dns`). A VM on a lab or management bridge cannot
be reached from the owner's LAN. A workstation shall have several interfaces: management on
one bridge, the LAN by DHCP on another, each with its own addressing, and nothing shall
become reachable that the configuration does not allow.

## Configuration

A workstation lists `interfaces` instead of `network`:

```json
"interfaces": [
  {"name": "mgmt", "bridge": "vmbr1", "ip": "10.0.0.85/24", "gateway": "10.0.0.1", "dns": ["10.0.0.1"]},
  {"name": "lan", "bridge": "vmbr0", "dhcp": true}
]
```

| Key | Meaning |
| --- | --- |
| `name` | short role for display, `^[a-z][a-z0-9-]{0,14}$`, unique in the workstation |
| `bridge` | Proxmox bridge, same pattern as `defaults.bridge` |
| `vlan` | optional VLAN tag, 1 to 4094 (Proxmox `tag=`) |
| `mac` | optional fixed MAC address, unicast; otherwise Proxmox picks one and it is kept |
| `dhcp` | `true`: the guest asks DHCP (IPv4) |
| `ip` | static address/prefix (IPv4 or IPv6); exactly one of `dhcp: true` and `ip` |
| `gateway` | optional, static interfaces only, same family and inside the interface's network; at most one interface of a workstation has one |
| `dns` | optional, up to 3 addresses; Proxmox knows only one name-server list per VM, so the lists of all interfaces are joined (in order, without repeats) and may hold 3 addresses together |

Rules checked by `validate`:

- 1 to 8 interfaces; the **first one is the management interface**: it must be static. Its
  address is the one the service uses for SSH (provisioning), browser URLs, the kiosk and
  the TLS certificate.
- At most one `gateway` in the workstation.
- `provisioning.source_network` must lie inside the management interface's network, or the
  management interface carries the gateway: the host's SSH path never needs another
  interface.
- No two interfaces on the same bridge with the same VLAN tag; no two static interfaces
  with overlapping networks; MAC addresses unique in the configuration.
- `network` and `interfaces` exclude each other; one of them is required.

The old `network` block keeps its meaning: one interface named `main` on
`defaults.bridge`, static, with its gateway and DNS. `defaults.bridge` is required only
when a workstation uses `network`. A configuration written for 0.1.x plans and creates
exactly what it did before.

## Proxmox

Interface *i* becomes `net<i>` and `ipconfig<i>`:

- `net<i>`: `virtio[=MAC],bridge=BRIDGE[,tag=VLAN]`;
- `ipconfig<i>`: `ip=dhcp`, or `ip=CIDR[,gw=GW]` (IPv6: `ip6=CIDR[,gw6=GW]`);
- `nameserver`: the joined DNS list, if any.

`create_vm` sends all of them. For an existing VM tagged `workstation`, `plan` compares
each slot: the model, bridge, tag and (when configured) MAC of `net<i>`, the keys of
`ipconfig<i>`, the name-server list, and any `net<j>` beyond the configured interfaces.
A difference is one step, `set_network`, with the options to set and the slots to delete.
A slot that is rewritten keeps its current MAC unless one is configured, so the guest sees
the same NIC. A VM whose interfaces match gets no network step: the VMs built from a
single `network` block (`net0: virtio=<generated MAC>,bridge=…`, `ipconfig0: ip=…,gw=…`)
plan as before.

`apply` runs `set_network` like this: if the VM runs, shut it down; write the options and
`delete`; start it again; forget the guest's SSH host key trusted on first use. The
interface addresses come from cloud-init, which reads them at boot; Proxmox gives changed
cloud-init data a new instance id, so cloud-init applies the network again at that boot
and also makes new SSH host keys (the same reason `create_vm` forgets the key). No other
step changes, and the step touches only the configuration's own VMs (a VM not tagged
`workstation` is still left alone).

## Guest

The firewall stays keyed on **source networks, never on interfaces**: SSH from
`provisioning.source_network` (and the browser and stream networks with `usb.remote:
usbip`), each browser port from `browser.allowed_networks`, Sunshine's ports from
`stream.allowed_networks`. These rules match on every interface. The DHCP client rule
already in the table lets the LAN interface get its lease.

With two or more interfaces a forged source address is the new risk: a host on the LAN
could send packets that claim to come from the management network. The table then gets a
reverse-path check in `prerouting`: a packet is dropped unless the route back to its
source leaves through the interface it arrived on (`fib saddr . iif oif missing drop`),
with the usual exceptions (loopback, DHCP replies, IPv6 router advertisements and
neighbour solicitations from `::`). A workstation with one interface gets byte-for-byte
the table it got before. The guest document carries `reverse_path_filter: true|false`.

`status` shows the global addresses the guest reports per interface (`addresses`), so the
DHCP address of the LAN interface can be read without logging in.

## Rulings

| Ruling | Cost if wrong |
| --- | --- |
| The first interface is management and must be static | a DHCP-only management network cannot be used; swap the order or give it a static address |
| One gateway per workstation; a DHCP interface may bring a second default route, which the static gateway outranks (netplan gives DHCP routes metric 100, static ones 0) | if a guest image ranks them otherwise, internet traffic leaves through the LAN; management SSH is unaffected because it is on-link |
| `set_network` restarts a running VM | a running session ends; without a restart the new interface would have no address until the next boot |
| The host key is forgotten after `set_network` (trust on first use again, as after `create_vm`) | one more first-use moment for the guest key, right after the service's own restart |
| Reverse-path check only with two or more interfaces | asymmetric routing (a LAN client from another subnet answered through the management gateway) is dropped; give the LAN interface the gateway in that case |
| DNS lists are joined into one VM-wide list | per-interface resolvers cannot be expressed through Proxmox cloud-init |
| Same bridge and tag twice is refused | two NICs in one segment (bonding experiments) are not possible through the service |
| The TLS certificate names only the management address | browsers on the LAN see a name mismatch on the self-signed certificate; the fingerprint shown by `status` still identifies it |

## Not in scope

IPv6 autoconfiguration/DHCPv6 on an interface, per-interface firewall zones, bonds, MTU,
Proxmox's own firewall flag on the NIC, and policy routing.
