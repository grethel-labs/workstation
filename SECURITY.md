# Security policy

This is a preview with no stable release. Report vulnerabilities privately through
[GitHub Security Advisories](https://github.com/grethel-labs/workstation/security/advisories/new),
including a redacted reproduction. Reports are handled on a best-effort basis. Never post
credentials in an issue.

## How it handles secrets and access

- Secrets (Proxmox API token, user passwords) are given only as `env:` or `file:`
  references and resolved at runtime. They are not written to cloud-init, the VM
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
- The guest firewall (nftables) drops incoming traffic except SSH from the provisioning
  network and the browser and streaming ports from the networks you configure
  (`browser.allowed_networks`, `stream.allowed_networks`). Sunshine's web interface port
  (47990) is not opened; the service reaches it only over SSH inside the guest.

## Trade-offs you should know

- The GPU console logs one user in automatically. While it is streamed it never locks or
  blanks: a lock switches the console to a greeter on another VT and the stream turns black,
  so the two cannot be combined. Anyone at the host's monitor, or holding a paired Moonlight
  client, uses that session. Do not put a user with sensitive data on the console of a host
  that others can walk up to. With `stream.enabled: false` the console locks as usual
  (Xfce's defaults; settings the user changed are kept).
- Moonlight pairing on the host trusts the workstation it pairs with on first use.
