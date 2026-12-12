"""Software sets of the guest: Ubuntu packages and Flathub applications, chosen by settings."""
from __future__ import annotations

# Every desktop session gets the rice: icons, fonts, launcher, SVG renderer for the mood wallpaper.
RICE_APT = ('papirus-icon-theme', 'fonts-inter', 'fonts-jetbrains-mono', 'fonts-noto-color-emoji', 'rofi',
            'librsvg2-bin', 'xfce4-whiskermenu-plugin')

APT = {
    'dev': ('git', 'build-essential', 'python3-venv', 'python3-pip', 'pipx', 'nodejs', 'npm', 'golang-go', 'rustc',
            'cargo', 'podman', 'neovim', 'ripgrep', 'fd-find', 'jq', 'shellcheck', 'tmux'),
    'creative': ('blender', 'kdenlive', 'gimp', 'krita', 'inkscape', 'obs-studio', 'audacity'),
    'gaming': ('openjdk-21-jre', 'mangohud'),
    'tv': ('openbox', 'xdotool', 'librsvg2-bin', 'fonts-inter', 'unclutter'),
}
FLATPAK = {
    'dev': ('com.visualstudio.code',),
    'creative': (),
    'gaming': ('org.prismlauncher.PrismLauncher',),
    'tv': ('org.mozilla.firefox', 'com.github.iwalton3.jellyfin-media-player', 'com.spotify.Client',
           'org.DolphinEmu.dolphin-emu'),
}
FLATHUB = {
    'url': 'https://dl.flathub.org/repo/flathub.flatpakrepo',
    'sha256': '3371dd250e61d9e1633630073fefda153cd4426f72f4afa0c3373ae2e8fea03a',
}
USBIP_APT = ('linux-tools-common',)  # plus linux-tools-$(uname -r), resolved on the guest
CEC_APT = ('cec-utils', 'xdotool')


def selection(bundles: list[str], session: str, usbip: bool, cec: bool) -> tuple[list[str], list[str]]:
    """Return (apt packages, flatpak ids) for the chosen bundles, without duplicates, in a stable order."""
    names = list(bundles) + (['tv'] if session == 'tv' and 'tv' not in bundles else [])
    apt: list[str] = list(RICE_APT) if session == 'desktop' else []
    flat: list[str] = []
    for name in names:
        apt += APT[name]
        flat += FLATPAK[name]
    if usbip:
        apt += USBIP_APT
    if cec:
        apt += CEC_APT
    return list(dict.fromkeys(apt)), list(dict.fromkeys(flat))
