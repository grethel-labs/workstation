# Service contract

`./bin/service OPERATION --config PATH [--format human|json] [--only NAME] [--yes]`

| Operation | What it does | Exit code |
| --- | --- | --- |
| `validate` | checks the configuration ([schema](../config/schema.json) plus the rules in `workstation/config.py`); opens no connection | 0 valid, 2 invalid |
| `plan` | reads Proxmox and the host, prints the steps `apply` would take and any problem (GPU memory budget, a VM with the configured VMID that is not tagged `workstation`); changes nothing | 0, 1 when blocked |
| `apply` | carries out the plan in order, stops at the first failure; refuses to start when the plan has a problem; safe to repeat | 0, 1 |
| `status` | VM state, GPU profile, renderer and Vulkan device seen in the guest, browser session URLs and certificate fingerprints, Sunshine, kiosk | 0, 1 |
| `health` | like `status`, and judges it: OpenGL on virgl, Vulkan on Venus (venus profile), every browser session answering TLS, Sunshine running, kiosk showing the configured workstation | 0 healthy, 1 unhealthy |
| `destroy` | turns off a kiosk showing the VM, stops and deletes the VM with its disks; needs `--yes`; refuses a VM not tagged `workstation` | 0, 1, 2 without `--yes` |
| `backup`, `restore`, `upgrade` | not implemented | 3 |

Exit code 2 also means an invalid configuration or an unknown `--only` name; 4 is reserved
for `unsupported`. `--only NAME` limits an operation to one workstation; the kiosk is in
scope only when it shows that workstation. With `--format json` every operation prints
one JSON object. No output contains a resolved secret.
