# Security policy

This is a preview with no stable release. Report vulnerabilities privately through
[GitHub Security Advisories](https://github.com/grethel-labs/workstation/security/advisories/new),
including a redacted reproduction. Reports are handled on a best-effort basis. Never post
credentials in an issue.

## How it handles secrets and access

- Secrets (Proxmox API token, user passwords) are given only as `env:`, `file:` or
  `openbao:MOUNT/PATH#FIELD` references and resolved at runtime. OpenBao is read with a
  token or an AppRole whose own credentials are `env:`/`file:` references, over TLS checked
  against a CA file or a pinned fingerprint; errors name the reference, never a value. They are not written to cloud-init, the VM
  configuration, logs or output; passwords reach the guest over SSH standard input.
- Kiosk pairing: the PIN reaches the guest on standard input; the guest accepts a pairing
  only when exactly one is waiting, so a guest user's own pairing attempt is never taken
  for the kiosk. On the host the PIN is an argument of `moonlight pair` (visible to root).
- The host helper is reached with an SSH key bound to a forced command
  (`command="/usr/local/sbin/workstation-host",restrict`). It accepts a fixed set of verbs
  and refuses anything else. On a Proxmox cluster, root's `authorized_keys` is shared by
  all nodes, so the key works on every node; install the helper on every node.
- Browser sessions use TLS with a certificate generated in the guest; `status` prints its
  SHA-256 fingerprint so you can check it out of band. Plain HTTP is not served.
- Each browser session asks for its user's password (KasmVNC Basic auth), unless
  `browser.sign_in` is set. Then a gate (Caddy, `workstation-gate.service`, as user `caddy`)
  takes the browser port and asks the sign-in (`sign_in.check`, such as authentik's forward
  auth URL under the published name) about every request, with that request's cookies. Only
  a 2xx answer lets it through, and only to the session of the guest user whose name the
  answer gives in `sign_in.user_header`; anyone else the sign-in lets in gets 403. The gate
  removes that header from the request first, so a client cannot bring its own. The
  sessions then listen on 127.0.0.1 only and ask for no password of their own. So it does
  not matter where a request comes from: without a valid sign-in there is no desktop.
- The private key of that certificate (`/etc/workstation/tls/key.pem`) belongs to the group
  `caddy` when a gate serves it, so no desktop user can read it; the sessions behind the gate
  get a local certificate of their own. Without `browser.sign_in` each session serves the
  certificate itself, as its own user, so the desktop users can read the key.
- A key that was once readable stays the same when `apply` changes its group. To replace it,
  as a step of its own: delete `key.pem` and `cert.pem` in `/etc/workstation/tls` in the
  guest and run `apply` (with `tls_cert` and `tls_key`, change them in the configuration).
  The fingerprint changes: whatever has pinned the certificate must be told the new one.
- The guest firewall (nftables) drops incoming traffic except SSH from the provisioning
  network and the browser and streaming ports from the networks you configure
  (`browser.allowed_networks`, `stream.allowed_networks`). Sunshine's web interface port
  (47990) is not opened; the service reaches it only over SSH inside the guest. The rules
  match source networks on every interface. A workstation with several `interfaces` also
  gets a reverse-path check: a packet is dropped unless the route back to its source leaves
  through the interface it arrived on, so a host on the LAN cannot borrow an address of the
  management network. The certificate of the browser sessions names the management address
  only; from another interface's address the browser warns about the name, and the
  fingerprint is what identifies the guest.

- Direct host display (`host_display.mode: direct`): the VM's screen is a SPICE socket
  without a password under `/run/workstation` (directory `0750`, socket `0660`, group
  `ws-kiosk`); only root and the kiosk user can open it. It is never on the network.
- Host USB devices (`usb.host_devices`) are taken from the host while the VM runs.
- Remote USB (`usb.remote: usbip`): users log in over SSH with their password from the
  browser and stream networks; each may open only their own reverse tunnel port
  (`PermitListen`), and `ws-usb` attaches only through that port with a fixed sudo rule.
- The TV launcher listens on `127.0.0.1:8765` inside the guest; launching needs a custom
  header, so web pages in the guest's browser cannot trigger it.

## Trade-offs you should know

- The TV session (`session: tv`) logs its user in automatically and never locks: whoever
  is in front of the TV, or opens the mirrored browser session with that user's password,
  uses it. Do not keep personal data in the TV user's account beyond the streaming logins.

- The GPU console logs one user in automatically. While it is streamed it never locks or
  blanks: a lock switches the console to a greeter on another VT and the stream turns black,
  so the two cannot be combined. Anyone at the host's monitor, or holding a paired Moonlight
  client, uses that session. Do not put a user with sensitive data on the console of a host
  that others can walk up to. With `stream.enabled: false` the console locks as usual
  (Xfce's defaults; settings the user changed are kept).
- Moonlight pairing on the host trusts the workstation it pairs with on first use.
