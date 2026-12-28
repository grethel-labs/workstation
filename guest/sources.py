"""Where a left out file can be fetched again: fixed HTTPS hosts per kind, a checksum, nothing secret.

A source is [kind, url, algorithm, checksum]. The stock-take writes it into the point, a restore fetches it
(guest/reload.py). Configured mods have none: their address is the operator's to choose, and `apply`
installs them anyway."""
from __future__ import annotations

import re
import urllib.parse

# A leading dot: any host below this domain. The same list holds for the address and for every redirect.
HOSTS = {
    'huggingface': ('huggingface.co', '.huggingface.co', '.hf.co'),
    'ollama': ('registry.ollama.ai', 'dd20bb891979d25aebc8bec07b2b3bbc.r2.cloudflarestorage.com'),
    'minecraft': ('piston-data.mojang.com', 'piston-meta.mojang.com', 'launchermeta.mojang.com', 'launcher.mojang.com',
                  'libraries.minecraft.net', 'resources.download.minecraft.net'),
    'mod': ('cdn.modrinth.com',),
}
SUMS = {'sha1': re.compile(r'[0-9a-f]{40}'), 'sha256': re.compile(r'[0-9a-f]{64}')}
URL_LENGTH = 2000


def allowed(kind: str, url: str) -> bool:
    """Whether this kind may be fetched from this address (a redirect may carry a query)."""
    try:
        parts = urllib.parse.urlsplit(url)
        host, port = parts.hostname or '', parts.port
    except ValueError:
        return False
    if parts.scheme != 'https' or parts.username or parts.password or port not in (None, 443):
        return False
    return any(host == h or (h.startswith('.') and host.endswith(h)) for h in HOSTS.get(kind, ()))


def valid(source) -> bool:
    """A source as a point may hold it. No query: that is where a token would be."""
    if not (isinstance(source, list) and len(source) == 4 and all(isinstance(x, str) for x in source)):
        return False
    kind, url, algo, checksum = source
    return (len(url) <= URL_LENGTH and url.isascii() and url.isprintable() and not set(url) & set(' ?#\\')
            and allowed(kind, url) and algo in SUMS and bool(SUMS[algo].fullmatch(checksum)))
