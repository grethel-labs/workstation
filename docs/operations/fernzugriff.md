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

## Der Browser-Desktop am Handy (Workstation vom Handy bedienen)

Die Einstellung `browser.phone` je Workstation wählt, was die Seite am Handy tut:

| Wert | Am Handy |
|------|----------|
| `controls` (Vorgabe) | Der Desktop behält seine Größe; Verschieben, Zoomen, Tastenleiste (unten beschrieben). |
| `format` | Zusätzlich schaltet **der Desktop selbst** ins Handy-Format (nächster Abschnitt). |
| `off` | Die Seite bleibt am Handy wie am Rechner. |

Auf Geräten mit Touch-Bildschirm, deren kürzere Seite unter 600 Punkten liegt (Handys, nicht Tablets
oder Rechner), schaltet die Seite von selbst um:

- **Der Desktop behält seine Größe.** Das Handy stellt nichts um, auch nicht für Moonlight. Beim Öffnen
  ist er mindestens halb so groß wie echt (lesbar); ein Finger verschiebt, zwei Finger auseinander oder
  zusammen vergrößern und verkleinern, „Ganz“ zeigt alles. Eine noch nie von einem Rechner geöffnete
  eigene Browser-Sitzung hat die KasmVNC-Voreinstellung 1024×768.
- **Maus:** Tippen ist ein Klick, lange drücken oder mit zwei Fingern tippen ein Rechtsklick (auch Knopf
  „Rechtsklick“), mit zwei Fingern schieben scrollt (auch Knopf „Scrollen“ für einen Finger), „Ziehen“
  zieht mit gedrückter Taste (Fenster verschieben, Text markieren).
- **Leiste unten:** Tastatur, Esc, Tab, Strg und Alt (rasten ein), Pfeile; „▾“ klappt sie weg. Die
  KasmVNC-Leiste am linken Rand bleibt, ihre Knöpfe sind am Handy fingergroß.
- **Mauszeiger:** so groß wie das Bild, in das er zeigt, also im selben Verhältnis wie am Rechner.
- **Stream:** beim ersten Mal das Profil `mobile`; was man danach im Zahnrad ändert, bleibt.
- **„Desktop-Ansicht“** stellt die bisherige Bedienung wieder her und merkt sich das; „📱 Handy-Ansicht“
  führt zurück.
- **Vollbild:** „Zum Home-Bildschirm“ (Teilen-Menü) öffnet den Desktop ohne Adressleiste.
- Mit `"quality": "off"` bleibt die KasmVNC-Seite unverändert, also ohne all das.

### Handy-Format (`browser.phone: format`)

Der Desktop bekommt die Form des Handy-Bildschirms (hochkant oder quer, folgt dem Drehen) und Xfce skaliert
mit 2. Er ist dabei mindestens 540 Punkte breit und 380 hoch (etwa 300 ohne Leisten), damit übliche Programme
hineinpassen; die Seite zeigt ihn ganz, auf schmalen Handys also verkleinert (kleine Schrift: mit zwei Fingern
zoomen). Braucht ein geöffnetes Fenster mehr (seine Mindestgröße), wächst der Desktop in derselben Form, bis
höchstens 1400 Punkte je Seite; kleiner wird er erst wieder beim nächsten Umstellen (z. B. Drehen).

- **Startseite:** statt des Desktops große Kacheln, eine je Starter des Docks, dazu „Alle Apps“, Uhr und
  Abmelden. Sie folgt dem Theme (ohne Theme: die Farben des Systems). „Home“ holt sie, dort nochmal „Home“
  führt zurück zu den Programmen.
- **Programme** füllen das Bild, ohne Titelleiste. „Fenster“ zeigt die offenen als Karten mit Symbol und Titel
  (antippen: nach vorn; „Schließen“ auf der Karte).
- **Von der Startseite gestartete Programme** gehören der Sitzung der Person, nicht dem Dienst: ein Neustart
  des Wächters oder ein `apply` beendet sie nicht. Die Startseite läuft als Dienst im systemd-Benutzermanager
  (für Browser-Personen ist „lingering“ an); ohne ihn gibt es keine Startseite, nur den Desktop, und das
  Journal sagt es.
- **Was sich ändert:** Bildschirmgröße, Skalierung und Mauszeiger; vorhandene Fenster werden maximiert; das
  Dock ist ausgeblendet; die obere Leiste (Menü, Fenstermenü statt Taskliste und Arbeitsflächen, Infobereich
  mit Netz, Ton und Benachrichtigungen, Uhr, Abmelden) verschwindet unter Programmen und steht auf der
  Startseite oben. Die Finger und die Tastenleiste arbeiten wie am Handy (unten).
- **KasmVNC-Griff:** am linken Rand ausgeblendet; „Mehr“ → „Anzeige“ holt ihn.
- **Zurück:** sobald die Seite an einem Rechner (oder Tablet) geöffnet wird, „Desktop-Ansicht“ gewählt wird
  oder ein Moonlight-Stream startet. Startseite und Karten werden als Erstes beendet; alles Geänderte wird
  vorher gesichert und genau zurückgestellt, das dauert wenige Sekunden. Das gilt auch, wenn der Wächter
  gerade nicht lief: er liest beim Start nach, was seitdem gewünscht wurde. Der Mauszeiger wird dabei auch in schon laufenden Programmen wieder normal groß; steht
  die Größe auf dem Standard (0), sagt das Zurückstellen ihnen kurz 24 und setzt dann wieder 0. Ein Fenster, das es schon vorher gab, bekommt seinen alten Platz und seine alte
  Größe (maximierte bleiben maximiert). Ein Fenster, das erst am Handy dazukam oder nicht mehr auf den
  Bildschirm passt, erscheint mit zwei Dritteln der Arbeitsfläche in der Mitte, weitere jeweils etwas
  versetzt; Programme, die sich selbst maximiert öffnen, bleiben maximiert. Einen
  Zeitablauf gibt es nicht: ohne eines davon bleibt das Format, auch nach Schließen der Seite.
- **Wer umstellen darf:** jede Person nur ihre eigene Sitzung; die Konsole nur, wer sie hält (mit
  `one_desktop` bekommt man sie durch die Anmeldung) und nur, wenn niemand sie streamt. Sonst gilt
  `controls`. Ein Moonlight-Stream, der nur **getrennt** und nicht beendet wurde, zählt weiter als laufend.
- **Grenzen:** Braucht ein Programm mehr als den größten Handy-Desktop, ragt sein Fenster hinaus und muss
  auf der Seite verschoben werden. Nur Programmfenster werden maximiert;
  offene Dialoge werden in den Bildschirm geschoben (ein Dialog, der größer als der Bildschirm ist, ragt
  hinaus). Die Widgets eines Themes sind für den großen Bildschirm gebaut; die Startseite deckt sie ab.
- **Nicht möglich:** mit `session: tv` (das TV-Bild behält seine Größe) und mit `quality: off`.

**Gesten im Handy-Format:**

| Geste | Wirkung |
| --- | --- |
| Tippen | Klick |
| Zweimal tippen | Doppelklick (der zweite Tipp landet auf dem ersten) |
| Ein Finger wischen | scrollt, der Inhalt folgt dem Finger, mit Nachlauf; die nächste Berührung hält an |
| Halten, loslassen | Rechtsklick (ein Ring zeigt, dass das Halten greift) |
| Halten, dann bewegen | zieht mit gedrückter Maustaste (Fenster, Regler, Text markieren, Symbole) |
| Zwei Finger tippen | Rechtsklick |
| Zwei Finger spreizen/zusammen | vergrößert und verkleinert; fast ganz zusammen rastet „alles sichtbar“ ein |
| Zwei Finger schieben | vergrößert: verschiebt die Ansicht, sonst: scrollt |
| Auf der Leiste nach rechts/links wischen | voriges/anderes Fenster (Alt+Tab, Alt+Umschalt+Tab) |

Gesten vom Bildschirmrand gibt es nicht; die gehören iOS und Safari.

**Leiste im Handy-Format:** Tastatur, **Zurück** (Alt+Links), **Home** (Startseite, nochmal tippen holt die
Programme zurück; Strg+Alt+H), **Fenster** (Karten; Strg+Alt+S), **Schließen**
(das Programmfenster vorn, nie den Desktop: Strg+Alt+W, nur im Handy-Format belegt) und „Mehr“ mit Esc, Tab, Strg, Alt, Pfeilen, Rechtsklick, Scrollen, Ziehen, Zoom und
„Anzeige“ und „Desktop-Ansicht“. Strg+Alt+H, S und W sind nur im Handy-Format belegt.

Das Scrollen geht in Rasten des Mausrads (mehr kennt der Desktop nicht): in Chrome springt der Inhalt je
Raste um etwa ein Siebtel der Bildschirmhöhe.

**Sonderzeichen:** Das betrifft **nur den gespiegelten Desktop** (`one_desktop`, `mirror_console`); eine
eigene Browser-Sitzung und Moonlight sind nicht betroffen. Am gespiegelten Desktop kommt ein Zeichen
außerhalb der US-Belegung nur an, wenn die Workstation ihm eine freie Taste gibt. Immer belegt sind
ä ö ü Ä Ö Ü ß € § °, dazu als Standard é è à ç ñ ê â î ô û ù µ (samt Großbuchstaben). Mehr freie Tasten
gibt es nicht. Eigene Zeichen setzt `browser.extra_characters` (höchstens 12, Latin-1 und œ), zum Beispiel
`"extra_characters": "åø"`; sie gehen vor und verdrängen die letzten des Standards, `apply` nennt diese
(`characters_without_key`). Eine geänderte Liste gilt nach einem Neustart der VM. Alle anderen Zeichen
(etwa ł) gehen dort weiter verloren.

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
  „Desktop (NAME)“; wer **seinen** Eintrag startet, bekommt die Konsole. Wer sie schon hat, ist beim
  ersten Versuch verbunden. Sonst schlägt der erste Start fehl („Failed to start the specified
  application“): Sunshine läuft in der Sitzung der bisherigen Person und endet mit ihr. Die Konsole wird
  nach 3 s umgestellt; nach etwa 20 Sekunden noch einmal verbinden (gemessen: nach 15 bis 17 Sekunden
  antwortet Sunshine wieder; mit offener Speicherfrage bis zu 10 Sekunden länger). Läuft in Moonlight
  noch die Sitzung der anderen Person („läuft gerade“), muss sie zuerst beendet werden (in Moonlight
  die laufende App beenden), sonst startet der eigene Eintrag nicht.
  Sunshines Anmeldung auf dem Mac/iPad bleibt dabei gekoppelt. Wer den Eintrag eines anderen startet,
  nimmt diesem die Konsole weg; das ist so gewollt (die Konsole sperrt nie).
- **Was beim Wechsel mit offenen Programmen geschieht:** Zuerst wird jedes Programmfenster wie mit dem
  X-Knopf geschlossen; ein Programm mit ungespeicherter Arbeit fragt dann nach. Die bisherige Person
  (oder wer den Bildschirm sieht) hat 10 Sekunden. Danach wird die Sitzung beendet, **auch wenn nicht
  gespeichert wurde**. Wer das nicht will, speichert vor dem Wechsel.
- **Ein Desktop pro Person (`one_desktop`, braucht `follow_console` und den Browser):** Browser und Moonlight
  zeigen dieselbe Sitzung. Jeder Halter bekommt im Browser keinen zweiten Desktop, sondern die Konsole
  gespiegelt (wie ein weiterer Bildschirm: Fenster ordnen sich neu, die Sitzung ist dieselbe). Wer sich im
  Browser anmeldet (Seitenaufruf der eigenen Sitzung) oder in Moonlight den eigenen Eintrag startet, bekommt
  die Konsole; der **letzte gewinnt**. Die bisherige Konsolensitzung wird beendet wie oben beschrieben
  (Fenster schließen, 10 Sekunden zum Speichern, dann Abmelden). Nur **ein**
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
- Gemessen ist nur die Strecke im Testnetz (unten); die Bitraten sind Richtwerte aus der
  Sunshine-Praxis.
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
   Meldet Moonlight „Incorrect PIN“, die Kopplung dort neu beginnen (neue PIN) und `--pair` erneut
   ausführen. Das trat in Tests einmal auf und ließ sich nicht wiederholen.
5. **Empfohlene Einstellungen** (Zahnrad in Moonlight): 1080p, 60 fps, Codec H.264, Bitrate 20 Mbit/s im
   Heimnetz; bei schwachem WLAN 30 fps und 8–10 Mbit/s. Videodekoder auf „Automatisch“.

Kopplungen ansehen oder entfernen (der Verwaltungsrechner):

```sh
./bin/service moonlight --config lab-workstation.json --only ws-main --list
./bin/service moonlight --config lab-workstation.json --only ws-main --unpair "Altes Gerät"
```

`--list` zeigt die gekoppelten Geräte, wer die Konsole hält, ob sie eine Sitzung hat, ob Sunshine läuft und
die Adressen der VM.

#### Bild und Rechenlast

Die virtuelle Grafikkarte kann kein Video kodieren, Sunshine kodiert H.264 mit der CPU (`libx264`).
Gemessen auf einer Test-VM (4 Kerne), Moonlight im selben Rechner-Netz, Testbild mit 60 Bildern pro
Sekunde, je 2 Messungen:

| Stream | Vorgabe (`superfast`, 2 Threads) | `ultrafast`, 4 Threads |
| --- | --- | --- |
| 1080p, 60 fps angefragt | 60 Bilder/s, Sunshine 85 % eines Kerns | 60 Bilder/s, 70 % eines Kerns |
| 720p, 60 fps angefragt | nicht gemessen | 60 Bilder/s, 57 % eines Kerns |

Das ist keine Zusage: Spiele und Video belasten dieselben Kerne, und über WLAN oder Internet kommt
weniger an. Ändern lässt es sich je Workstation; `ultrafast` spart etwas CPU und sieht bei gleicher
Bitrate unschärfer aus:

```json
"stream": { "enabled": true, "allowed_networks": ["10.0.0.0/24"],
            "encoder_preset": "ultrafast", "encoder_threads": 4 }
```

Die Meldungen `Failed to gain CAP_SYS_ADMIN` und `Couldn't get info for requested display []` im
Sunshine-Log gehören zur Bildaufnahme über X11 und sind hier harmlos, ebenso
`Couldn't set default-sink [auto_null]` beim Trennen (der Ton wurde im Stream mit Pegel nachgewiesen).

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

## Geprüft mit Moonlight (Test-VM, 2026-12-24)

Moonlight 6.2.0 ohne Bildschirm (Software-Dekoder) gegen Sunshine auf der Test-VM: Koppeln mit `--pair`,
Start des eigenen Eintrags, Bild, Ton, Trennen, erneut verbinden, Abmelden an der Konsole (die VM meldet
sich wieder an, der Stream geht danach), Wechsel über den Eintrag einer anderen Person, Ablehnung eines
Wechsels während eines laufenden Streams, Speicherfrage eines Editors beim Wechsel.

Handy-Format, live auf der Test-VM mit Chromium-Handy-Emulation: hochkant, quer und Drehen, Themes
`retro-space` und Xfce-Standard, zwei Konsolen-Personen, eigene Browser-Sitzung, zurück durch eine
Rechner-Seite und durch einen Moonlight-Start, Ablehnung während eines Streams, Neustart der Sitzung und
`apply` im Handy-Format, `controls` unverändert.

Handy-Gesten und Handy-Tasten, live auf der Test-VM mit echten Berührungsereignissen in Chromium (als
iPhone-Plattform, Gegenprobe der Tasten als Android): scrollen in Chrome, VS Code und Thunar, hochkant und
quer; Link antippen und „Zurück“; Datei per Doppeltipp öffnen; Kontextmenü durch Halten; Fenster ziehen;
Text markieren in Chrome und VS Code; Zoom und Einrasten; „Home“, „Fenster“, „Schließen“ und Wischen auf der
Leiste. Nur per Test (Node, ohne Browser): die Schwellen der Gestenerkennung und der Nachlauf.

Zurück an den Rechner und „Schließen“, live auf der Test-VM: ein kleines Fenster bekommt Platz und Größe
genau zurück, ein am Handy geöffnetes Terminal erscheint in der Mitte, nach etwa 2 Sekunden ist alles da;
„Schließen“ auf dem leeren Desktop tut nichts (Theme `retro-space`; der Abmelde-Dialog des Xfce-Desktops ist
nur per Test abgedeckt).

Startseite und Karten, live auf der Test-VM in Chromium (als iPhone), Theme `retro-space` und ohne Theme:
Kacheln, „Alle Apps“ mit Wischen, Programm starten, Karten wechseln und schließen, „Home“, Drehen; zurück
durch eine Rechner-Seite, „Desktop-Ansicht“ und den Befehl, den ein Moonlight-Start ausführt; Wächter mitten
im Umstellen beendet, Anmeldung am Rechner, Wächter wieder gestartet; von der Startseite gestartete Programme
laufen über Wächter-Neustart, zweites `apply` und die Rückkehr weiter (Konsole und eigene Browser-Sitzung). Abmelden von der Startseite ist nicht
ausprobiert.

## Nicht getestet

- Das Handy-Format an einem echten Gerät (Drehen, Adressleiste, Bildschirmtastatur).
- Ein echter Mac, ein iPhone oder iPad mit Moonlight, deren Dekoder, WLAN und Mobilfunk; der Mac-Browser
  zusammen mit `one_desktop`.
- Die Moonlight-Oberfläche selbst bei einem Wechsel (getestet über die Befehlszeile).
- Die Handy-Bedienung an einem **echten** iPhone oder Android-Gerät: wie sich die Gesten und der Nachlauf
  anfühlen, Bildschirmtastatur, Autokorrektur,
  Safe-Area, H.264 in Safari, „Zum Home-Bildschirm“. Geprüft ist sie nur in Chromium-Emulation und in
  WebKit (Playwright, Linux).
- Minecraft im Browser-Desktop (früher als schwarzes Fenster gemeldet): **nicht geprüft**, also nicht als
  gelöst anzusehen. Wer die Konsole hält, sieht mit `one_desktop` im Browser die Konsole mit ihrer GPU.
- Ende-zu-Ende über Heimnetz → VPS → Tunnel → Gate-Caddy (nur die Teilstrecken und die Test-VM).
- Safari/iOS/iPadOS (WebCodecs-Dekodierung dort wurde nicht ausprobiert), echte Mobilfunkstrecken.
- Moonlight/Sunshine von außerhalb des Labors, RDP, die Wirkung auf bestehende Workstations.
- CPU-Kosten des Browser-Desktops: Der H.264-Encoder läuft in Software; auf der Test-VM (4 Kerne) blieb der
  Xvnc-Prozess bei etwa 10 % Last mit einem Zuschauer.
