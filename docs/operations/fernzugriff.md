# Fernzugriff: flüssiger Desktop von außen

Stand: 2026-12-18. Gemessen auf einer Test-VM (4 Kerne, Venus-GPU, KasmVNC 1.5.2). Die Strecke
Heimnetz → VPS → Tunnel → Labor wurde nicht Ende-zu-Ende gemessen (siehe „Nicht getestet“).

## Warum der Browser ruckelte

Der KasmVNC-Client steht ab Werk auf **24 Bilder pro Sekunde** und auf dem Voreinstellungsmodus „2“
(Videobereiche auf 960×540 verkleinert, JPEG/WebP-Einzelbilder). Der Server (`-FrameRate 60`)
war es nicht: er schickt nur, was der Client verlangt. Dazu kam: Ohne FFmpeg-Bibliotheken im Gast
kann KasmVNC keinen H.264-Videostrom senden; auf einer schwachen Leitung schrumpft die
Bildrate dann auf wenige Bilder (gemessen: 4 fps bei 6 Mbit/s).

## Was jetzt eingestellt ist (`browser.quality`)

```json
"browser": { "enabled": true, "allowed_networks": ["10.94.0.0/24"], "quality": "wan" }
```

| Wert | gedacht für | Bilder/s | H.264-Qualitätswert | Datenrate (gemessen) |
| --- | --- | --- | --- | --- |
| `lan` | Heimnetz/Labor, Kabel oder gutes WLAN | 60 | 20 | 4,2 Mbit/s |
| `wan` (Standard) | Internet von zu Hause | 30 | 20 | 3,1–3,6 Mbit/s |
| `mobile` | Mobilfunk, schwaches WLAN, Hotel | 30 | 15 | 1,8–1,9 Mbit/s |
| `off` | KasmVNC-Werte unverändert | 24 | – | – |

`apply` installiert die FFmpeg-Bibliotheken (`libavcodec62` …), die KasmVNC zum H.264-Senden
lädt, und liefert die Seite des Clients mit diesen Voreinstellungen aus
(`/etc/workstation/kasm-www`, eine Kopie der KasmVNC-Seite mit einem kleinen Skript). Das Skript
setzt die Werte **einmal pro Profil und Browser**; was jemand danach im Client ändert
(Zahnrad → Stream Quality), bleibt erhalten. Wechselt man das Profil, setzt der Browser die Werte
beim nächsten Laden einmal neu. Der Client nimmt H.264 über WebCodecs; die Dekodierung läuft in
der Hardware von Mac, iPhone und iPad.

## Messung (Test-VM, Playwright/Chromium, 1600×900, drehende Zahnräder, 15–20 s)

Netz nachgebildet im Gast mit `tc netem`: „WAN“ = 40 ms ± 15 ms, 0,3 % Verlust, 15 Mbit/s;
„schwach“ = 60 ms ± 25 ms, 1 % Verlust, 6 Mbit/s. „Aktualisierungen/s“ sind gezeichnete
Bildänderungen im Browser, „p95“ der Abstand zwischen ihnen.

| Strecke | Einstellung | Aktualisierungen/s | p95-Abstand | Datenrate |
| --- | --- | --- | --- | --- |
| LAN | vorher (Werkseinstellung) | 24,4 | 50 ms | 5,3 Mbit/s |
| LAN | `lan` | 59,9 | 18 ms | 4,2 Mbit/s |
| WAN 15 Mbit/s | vorher | 23,8 | 67 ms | 5,3 Mbit/s |
| WAN 15 Mbit/s | `wan` | 28,1 | 67 ms | 3,6 Mbit/s |
| schwach 6 Mbit/s | vorher | **4,1** | **505 ms** | 2,1 Mbit/s |
| schwach 6 Mbit/s | `wan` | 9,5 | 227 ms | 2,4 Mbit/s |
| schwach 6 Mbit/s | `mobile` | **26,5** | 97 ms | 1,9 Mbit/s |

Weitere Beobachtungen: Die Voreinstellungen „3“ und „4“ des Clients (60 fps) laufen im LAN
(44 fps bei 11 Mbit/s), brechen aber auf 15 Mbit/s zusammen („4“ zeigte nichts mehr). Ein
H.264-Strom mit 60 fps kam auf der nachgebildeten WAN-Strecke nicht zuverlässig an; deshalb sind
60 fps nur im Profil `lan`.
Strecke VPS → Labor durch den Tunnel: 26 ms RTT, kaum Schwankung (5 Pings). Das Labor zur
öffentlichen Adresse des VPS schwankte stärker (25–81 ms).

## Besserer Client als der Browser

Reihenfolge für Sie (Mac, iPhone, iPad): **Moonlight** für Spiele und Video, der Browser für
alles andere. RDP ist unten bewertet, aber nicht eingebaut.

### Moonlight zur Sunshine-Konsole

- **Konsole wechselt mit der Person (`console_users`, `follow_console`):** Statt eines festen
  Konsolenbenutzers dürfen mehrere Benutzer die Konsole halten, einer zur Zeit:
  `"console_users": ["tgrethel"]` (der `console: true`-Benutzer bleibt der Start). Von Hand:
  `bin/service console --config … --set tgrethel` (beendet die bisherige Konsolensitzung; Browser-Sitzungen
  laufen weiter; die Kopplung mit Moonlight bleibt, Sunshines Zustand liegt gemeinsam in
  `/var/lib/workstation/sunshine`). Mit `"follow_console": true` zeigt Moonlight pro Benutzer einen Eintrag
  „Desktop (NAME)“; wer **seinen** Eintrag startet, bekommt die Konsole. Der erste Start schlägt dabei
  absichtlich fehl (die Konsole wird nach 3 s umgestellt): nach etwa 20 Sekunden noch einmal verbinden.
  Sunshines Anmeldung auf dem Mac/iPad bleibt dabei gekoppelt. Wer den Eintrag eines anderen startet,
  nimmt diesem die Konsole weg; das ist so gewollt (die Konsole sperrt nie).
- **Ein Desktop pro Person (`one_desktop`, braucht `follow_console` und den Browser):** Browser und Moonlight
  zeigen dieselbe Sitzung. Jeder Halter bekommt im Browser keinen zweiten Desktop, sondern die Konsole
  gespiegelt (wie ein weiterer Bildschirm: Fenster ordnen sich neu, die Sitzung ist dieselbe). Wer sich im
  Browser anmeldet (Seitenaufruf der eigenen Sitzung) oder in Moonlight den eigenen Eintrag startet, bekommt
  die Konsole; der **letzte gewinnt**. Die bisherige Konsolensitzung wird sauber beendet: erst bittet Xfce die
  Programme zu schließen (10 Sekunden zum Speichern), erst danach wird die Sitzung beendet. Nur **ein**
  Sunshine-Nutzer zugleich: **Wächter** – streamt der aktuelle Halter gerade mit Moonlight, wird ein Wechsel
  durch eine andere Person abgelehnt (Browser-Anmeldung: nur ins Log, Moonlight-Eintrag: Fehlermeldung,
  `console --set` mit Meldung), außer mit `bin/service console --set NAME --force`. Der Wächter-Dienst
  (`workstation-desktop-watch.service`) liest dafür das Log der Browser-Sitzungen. Nicht-Halter behalten ihren
  eigenen Desktop. Bewusst **nicht** gebaut: die „geparkte“ Konsole (schwarz mit Hinweistext) – der
  Wechsel startet die Konsole des Neuen direkt; Parken bräuchte einen eigenen Greeter/Bildschirm und
  ist ein Folge-Schritt.
- Zeigt **die Konsole** (den Benutzer mit `console: true`, hier `anna`), nicht die Browser-Sitzungen
  von `ben` oder `tgrethel`. Wer Moonlight nutzen will, muss die Konsole halten (siehe oben).
- Apps: Mac **Moonlight** (moonlight-stream.org, Version für macOS), iPhone/iPad **Moonlight Game
  Streaming** im App Store, Windows/Linux/Android ebenfalls Moonlight.
- Einstellungen für Internet: 1080p, 60 fps (30 fps bei Mobilfunk), Codec H.264 (HEVC nur, wenn
  Gerät und Server es können), Bitrate 15–20 Mbit/s (Mobilfunk 8–10), Rahmen-Pacing „niedrige
  Latenz“.
- Der Sunshine-Stream wurde hier bisher nur mit dem Kiosk (Moonlight auf dem Host) getestet, nicht
  von einem Gerät außerhalb. Bitraten sind Richtwerte aus der Sunshine-Praxis, nicht gemessen.
- Sunshine hört auf eigenen Ports (47984–48010, UDP/TCP). **Nie direkt ins Internet**, nur durch ein
  VPN (nächster Abschnitt).

### Moonlight einrichten: Schritt für Schritt (Mac, iPhone, iPad im Heimnetz)

Beispiel `ws-main` mit der LAN-Adresse `10.10.111.78` (die Adresse steht in `bin/service status`).
Voraussetzung: Das Gerät ist im selben Netz wie die VM (oder im VPN, das dieses Netz routet).

1. **Client installieren:** Mac: Moonlight von moonlight-stream.org; iPhone/iPad: „Moonlight Game Streaming“ im App Store.
2. **Host von Hand hinzufügen:** In Moonlight „Host hinzufügen“ (Plus-Symbol) und `10.10.111.78` eingeben.
   Die automatische Suche findet die VM nicht zuverlässig.
3. **PIN eintragen:** Moonlight zeigt eine vierstellige PIN. *Solange das Fenster offen ist*, führt die
   Administratorin oder der Administrator (später OpsTend) auf dem Verwaltungsrechner aus:

   ```sh
   echo 1234 | ./bin/service moonlight --config lab-workstation.json --only ws-main --pair "Timo Mac"
   ```

   (Das PIN-Beispiel `1234` durch die angezeigte ersetzen; der Name ist frei, z. B. der des Geräts.)
   Der Befehl wartet bis zu 120 Sekunden auf die offene Kopplung. Gibt es keine, meldet er:
   `no pending pairing: start pairing in Moonlight first`.
4. **Desktop wählen:** In Moonlight erscheint „Desktop (tgrethel)“ (bei `follow_console` je Benutzer ein Eintrag).
   Starten. Gehört die Konsole gerade jemand anderem, schlägt der erste Start einmal fehl; nach etwa
   20 Sekunden erneut starten. Läuft beim geplanten Wechsel ein Moonlight-Stream, bleibt die Konsole
   bei der Person, die gerade streamt.
5. **Empfohlene Einstellungen** (Zahnrad in Moonlight): 1080p, 60 fps, Codec H.264, Bitrate 20 Mbit/s im
   Heimnetz; bei schwachem WLAN 30 fps und 8–10 Mbit/s. Videodekoder auf „Automatisch“.

Kopplungen ansehen oder entfernen (der Verwaltungsrechner):

```sh
./bin/service moonlight --config lab-workstation.json --only ws-main --list
./bin/service moonlight --config lab-workstation.json --only ws-main --unpair "Altes Gerät"
```

`--list` zeigt die gekoppelten Geräte, wer die Konsole hält, ob sie eine Sitzung hat, ob Sunshine läuft und
die Adressen der VM.

#### „Kann nicht verbinden“

Der Reihe nach prüfen (`--list` zeigt die ersten beiden Punkte):

1. **Konsolensitzung:** `console_session=False` heißt, niemand ist an der Konsole angemeldet; Sunshine läuft
   dann nicht. Die VM meldet sich nach einer Abmeldung selbst wieder an (Wächter, alle 15 Sekunden geprüft,
   Neustart des Anmeldedienstes nach zwei Fehlprüfungen, höchstens eine halbe Minute später). Sonst
   `bin/service console --set tgrethel`.
2. **Sunshine:** `sunshine=False` bei vorhandener Sitzung: im Gast `journalctl` des Sunshine-Dienstes ansehen;
   `bin/service health` meldet `sunshine: down`.
3. **Firewall:** `stream.allowed_networks` muss das Netz des Geräts enthalten (z. B. `10.10.0.0/16`). Die
   Sunshine-Weboberfläche (Port 47990) bleibt absichtlich gesperrt.
4. **Adresse:** Hat die VM ihre LAN-Adresse per DHCP, im Router eine Reservierung für die MAC-Adresse der
   zweiten Karte eintragen, sonst ändert sich die Adresse, und der eingetragene Host passt nicht mehr.

#### Von außerhalb des Heimnetzes

Nur über ein eigenes VPN (WireGuard, Tailscale oder NetBird), das das LAN der VM routet; danach dieselben
Schritte mit derselben Adresse. Die Sunshine-Ports gehören nie direkt ins Internet. Das VPN von OpsTend verbindet
heute nur Hosts, keine Geräte (Ticket: opstend#393 für stabile Namen und Dienstadressen).

### RDP (xrdp) – bewertet, nicht eingebaut

Gründe dagegen: Eine RDP-Sitzung wäre ein dritter, getrennter Desktop (xrdp startet ein eigenes
Xorg, ohne die Venus-/virgl-GPU der Konsole); H.264/AVC444 verlangt in xrdp zusätzliche
Einrichtung (hier nicht ausprobiert); ein zusätzlicher Anmeldeweg (PAM) vergrößert die Angriffsfläche; der
Browser mit H.264 liefert jetzt vergleichbare Bildraten. Es wäre sinnvoll, wenn jemand die
Windows-App/Remmina zwingend braucht – dann als wählbare Funktion je Benutzer nachrüsten.

### Sicher von außen: VPN, keine offenen Ports

- OpsTends WireGuard-VPN (`GET /api/vpn`: Hub `node-cn-0001`, Netz 10.213.0.0/24) verbindet
  **Hosts** (der VPS `grethel-org` ist ein Peer), nicht persönliche Geräte. Für iPhone/iPad/Mac
  gibt es dort heute keine Client-Konfiguration.
- Empfehlung: ein VPN für Ihre Geräte (eigener WireGuard-Server, Tailscale oder NetBird; OpsTend
  erlaubt „Bring your own VPN“) mit Zugang zu 10.94.0.0/24 und dann Moonlight/Browser auf die VM-Adresse.
  Apps: **WireGuard** (Mac, iOS, iPadOS), **Tailscale**, **NetBird**.
- Der Browser-Zugang über `https://ws.grethel.org` (Anmeldung per authentik) bleibt der einfache Weg
  ohne VPN; er trägt jetzt H.264.
- Einen VPN-Eingang oder Port zu öffnen braucht Ihr ausdrückliches OK; das ist hier nicht geschehen.

## Nicht getestet

- `one_desktop`: Der Wächter gegen einen **echten** Moonlight-Stream (Sunshines Zustand `SUNSHINE_SERVER_BUSY` in
  `/serverinfo`) ist nur mit einem Ersatz getestet; ebenso fehlt der Test mit einem echten Mac-Browser/-Client.

- Die Kopplung mit `--pair` bis zum Erfolg wurde hier nicht mit einem echten Moonlight-Client wiederholt (nur Fehlermeldungen, `--list`, `--unpair`, Wächter live auf einer Test-VM geprüft).

- `follow_console` mit einem echten Moonlight-Client: getestet ist nur, dass der Eintrag (Sudo-Helfer) auf der
  Test-VM die Konsole umstellt (eigener Eintrag Exit 0, fremder Exit 3 mit Umstellung nach 3 s) und Sunshine danach
  beim neuen Benutzer mit dem gemeinsamen Zustand läuft. Ob Moonlight den fehlgeschlagenen Start sauber anzeigt, nicht.

- Ende-zu-Ende über Heimnetz → VPS → Tunnel → Gate-Caddy (nur die Teilstrecken und die Test-VM).
- Safari/iOS/iPadOS (WebCodecs-Dekodierung dort wurde nicht ausprobiert), echte Mobilfunkstrecken.
- Moonlight/Sunshine von außerhalb des Labors, RDP, Wirkung auf `ws-main` (siehe Übergabe).
- CPU-Kosten: Der H.264-Encoder läuft in Software; auf der Test-VM (4 Kerne) blieb der Xvnc-Prozess
  bei etwa 10 % Last mit einem Zuschauer.
