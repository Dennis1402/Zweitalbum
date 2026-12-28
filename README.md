<img src="app/icon.svg" width="96" alt="">

# Zweitalbum

Sichert alle Fotos und Videos aus [Immich](https://immich.app) fortlaufend in Google Drive, sortiert nach Aufnahmedatum:

```
Immich Backup/
├── Fotos/2026/03-März/
└── Videos/2026/03-März/
```

Zweitalbum läuft als App auf TrueNAS, liest die Originale direkt vom Datenträger und verändert sie nie. Weitere Ablageformate sind auswählbar.

<img src="docs/status.png" width="320" alt="Statusseite: 63 Prozent gesichert, dargestellt als Fotoalbum, dessen Seiten sich mit Bildern füllen">

## Installieren

1. TrueNAS: **Apps > Discover Apps**, dann die drei Punkte neben **Custom App** und **Install via YAML**.
2. Als Namen `zweitalbum` eintragen und den Inhalt von [`truenas.yaml`](truenas.yaml) einfügen. Es muss nichts angepasst werden.
3. Den **Einrichtungscode** aus dem App-Log ablesen: unter **Apps** auf `zweitalbum` tippen, dann unter **Workloads** beim Container `zweitalbum` das Log öffnen. Dort steht eine Zeile wie `Einrichtungscode: ABCDE-FGHJK`.
4. `http://TRUENAS-IP:30490` öffnen, den Code eingeben und einrichten: Immich-Ordner und Ablage auswählen, Google-Zugangsdaten eintragen, Passwort festlegen. Das geht nur in der ersten Stunde nach dem Start und nur in einem Browser zur selben Zeit. Ist die Zeit um, die App neu starten. Dann gilt ein neuer Code.
5. Den angezeigten Code bei Google eingeben. Ab dann läuft alles von selbst.

**Bereits eine frühere Version installiert?** Bei der App auf **Edit** gehen und den ganzen Inhalt durch `truenas.yaml` ersetzen. Einstellungen, Google-Anmeldung und Sicherungsstand bleiben erhalten. Ein Einrichtungscode ist dann nicht nötig.

### Updates

In `truenas.yaml` steht der Tag `:2` mit `pull_policy: always`. Bei jedem Start der App holt TrueNAS damit den neuesten Stand von Version 2, auch die wöchentlichen Sicherheitsupdates von Debian. Im laufenden Betrieb ändert sich nichts. **Zum Aktualisieren die App also stoppen und wieder starten**, einmal im Monat genügt normalerweise. Eine neue Hauptversion wie 3 kommt nie von selbst.

**Lieber selbst entscheiden?** Dann in **beiden** `image:`-Zeilen eine feste Version eintragen:

- `:2.1.2` ändert sich nie, bekommt aber auch keine Sicherheitsupdates.
- `:2.1.2-20261228` enthält dieselbe Version mit den Updates von Debian bis zu diesem Tag. Alle Tags stehen auf der [Paketseite](https://github.com/Dennis1402/Zweitalbum/pkgs/container/zweitalbum).
- `:2.1.2-20261228@sha256:…` startet genau dieses Image, selbst wenn jemand den Tag austauschen könnte. Die fertige Angabe steht nach jeder Veröffentlichung unter **Actions** in der Zusammenfassung des Laufs.

Neues läuft dann erst, wenn du dort etwas anderes einträgst. Auf demselben Weg geht es innerhalb von Version 2 auf einen früheren Stand zurück. Was für und gegen `:2` spricht, steht in [SECURITY.md](SECURITY.md#was-du-wissen-musst).

**Von Version 1 auf 2:** Den ganzen Inhalt durch die neue `truenas.yaml` ersetzen, nur den Tag zu ändern genügt nicht. Zweitalbum läuft jetzt ohne Root, und der kleine Dienst `rechte` übergibt beim Start den App-Speicher an den neuen Benutzer. Er beendet sich danach, das ist normal. Wer noch `:1` eingetragen hat, bleibt auf Version 1 und bekommt keine Updates mehr. Hast du die `volumes`-Zeile enger gefasst, übernimm sie wieder.

**Nach dem Update von 1.1.0 auf 1.2.0** einmal neu mit dem Passwort anmelden. Nichts wird neu hochgeladen. Zweitalbum vergleicht im Leerlauf nach und nach alle bisherigen Sicherungen mit den Originalen, höchstens 100 GB pro Tag. Der Fortschritt steht auf der Statusseite unter „Mit dem Original verglichen“.

### Zurück auf 1.2.0

Einstellungen, Passwort, Google-Anmeldung und Sicherungsstand bleiben erhalten, und nichts wird neu hochgeladen: Beide Versionen verwenden dieselben Tabellen und Spalten. Nur der App-Speicher muss vorher wieder Root gehören. Version 1 läuft zwar als Root, darf aber fremde Dateien nur lesen und startet sonst nicht (`attempt to write a readonly database`).

1. **Besitzer zurücksetzen:** Bei der App auf **Edit** gehen, in der YAML von Version 2 bei beiden Diensten statt `568:568` den Benutzer `0:0` eintragen (bei `rechte` in der Zeile mit `chown`, bei `zweitalbum` in der Zeile `user`) und speichern. Wer dort nach „Leserechte“ schon etwas anderes stehen hat, ersetzt das. Warten, bis die App läuft. Der Dienst `rechte` hat den App-Speicher `/data` dann an `0:0` übergeben. Meldet die App dabei „Kein Leserecht“, ist das für diesen Zwischenschritt egal.
2. **Version 1 eintragen:** Noch einmal auf **Edit** gehen und den ganzen Inhalt durch die [`truenas.yaml` von 1.2.0](https://github.com/Dennis1402/Zweitalbum/blob/fa7a41e4c677261d9176d392f4371d5c5336ecb6/truenas.yaml) ersetzen. Dort steht `ghcr.io/dennis1402/zweitalbum:1`. Statt `:1` geht auch das feste `:1.2.0`. Hast du die `volumes`-Zeile enger gefasst, übernimm sie wieder.
3. Auf der Statusseite steht jetzt Version 1.2.0.

Hast du Schritt 1 ausgelassen und Version 1 startet nicht, ist nichts verloren: Die YAML von Version 2 wieder einfügen und bei Schritt 1 beginnen.

Version 1 bekommt keine Updates mehr, auch keine Sicherheitsupdates von Debian, und kennt den Einrichtungscode nicht. Bleib deshalb nur so lange dort, wie es nötig ist. Wieder nach vorn geht es wie bei jedem Update von Version 1 auf 2: die aktuelle `truenas.yaml` einfügen, der Dienst `rechte` erledigt den Rest.

### Leserechte

Zweitalbum läuft als Benutzer `568:568`. Das ist `apps`, unter dem TrueNAS auch Immich normalerweise betreibt. Meist ist deshalb nichts zu tun. Darf die App die Dateien nicht lesen, steht das nach dem Start im App-Log und auf der Statusseite: „Kein Leserecht für …“, zusammen mit dem Besitzer. Bei der Einrichtung steht es schon unter dem Immich-Ordner. Findet die App Immich dort gar nicht erst, zeigt den Besitzer in der TrueNAS-Shell `ls -ln /mnt/tank/immich` (Pfad anpassen). Eine dieser drei Änderungen hilft. Nach dem Speichern startet die App neu und versucht nicht lesbare Dateien sofort noch einmal:

| Lage | Änderung in der YAML |
|---|---|
| Alle Dateien gehören einem anderen Benutzer, zum Beispiel `3000:3000` | Bei beiden Diensten statt `568:568` den Benutzer `3000:3000` eintragen |
| Nur eine Gruppe darf lesen, zum Beispiel `3001` | Beim Dienst `zweitalbum` die Zeile `group_add: ["3001"]` ergänzen |
| Verschiedene Besitzer oder nur Root darf lesen | Bei beiden Diensten statt `568:568` den Benutzer `0:0` eintragen **und** beim Dienst `zweitalbum` die Zeile `cap_add: [DAC_READ_SEARCH]` ergänzen |

`568:568` steht beim Dienst `rechte` in der Zeile mit `chown` und beim Dienst `zweitalbum` in der Zeile `user`. Beide müssen gleich sein, sonst startet die App nicht und nennt den Grund im Log.

`cap_add` hilft nur zusammen mit `0:0`. Bei `568:568` oder einem anderen Benutzer ohne Root ist die Zeile wirkungslos, weil Linux solche Sonderrechte beim Start nur an Root weitergibt. Umgekehrt genügt `0:0` allein auch nicht: Ohne `cap_add` darf Root im Container fremde Dateien nicht lesen.

Der letzte Fall entspricht Version 1: Die App darf dann alles unter `/mnt` lesen, aber weiterhin nichts ändern. Nimm ihn nur, wenn die anderen nicht passen.

### Logo in TrueNAS

In der App-Liste von TrueNAS steht bei Zweitalbum nur das allgemeine TrueNAS-Logo. Das ist bei allen Apps so, die über **Install via YAML** installiert werden: TrueNAS liest aus `truenas.yaml` kein Symbol, sondern trägt sein eigenes in eine Datei auf dem NAS ein. Dort lässt es sich austauschen. Das ist reine Optik und keine offizielle Einstellung von TrueNAS.

1. In der TrueNAS-Shell diesen Befehl einfügen. Er ändert nur die Zeile mit dem Symbol:

   ```
   sudo python3 -c 'import sys,yaml; p="/mnt/.ix-apps/app_configs/zweitalbum/metadata.yaml"; d=yaml.safe_load(open(p)); d["metadata"]["icon"]=sys.argv[1]; s=yaml.safe_dump(d); open(p,"w").write(s)' "https://raw.githubusercontent.com/Dennis1402/Zweitalbum/main/app/icon.svg"
   ```

2. Bei der App auf **Edit** gehen und ohne Änderung speichern. Erst dabei übernimmt TrueNAS das Symbol in die App-Liste. Die App startet einmal neu. Danach die Seite im Browser neu laden.

**Ohne Internet:** Das Bild lädt der Browser, nicht das NAS. Hat er keinen Zugriff auf GitHub, das Logo direkt als Base64-Daten-URI eintragen. In Schritt 1 dafür die Adresse am Ende samt Anführungszeichen ersetzen, die App muss dabei laufen und liefert das Logo selbst:

```
"data:image/svg+xml;base64,$(curl -fsS http://127.0.0.1:30490/icon.svg | base64 -w0)"
```

Heißt die App nicht `zweitalbum`, den Namen im Pfad anpassen. Updates und **Edit** behalten das Logo, nach einer Neuinstallation ist beides noch einmal nötig.

## Google-Zugang (einmalig, kostenlos)

1. **Webseiten einschalten:** Hier auf GitHub unter **Settings > Pages** als Quelle **Deploy from a branch**, Branch `main` und Ordner `/ (root)` wählen. Google verlangt diese Seiten.
2. **[Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com)** für ein Projekt aktivieren.
3. **[Branding](https://console.cloud.google.com/auth/branding)** ausfüllen und speichern:

   | Feld | Eintrag |
   |---|---|
   | App-Name | Zweitalbum |
   | Support-E-Mail, Entwicklerkontakt | deine E-Mail-Adresse |
   | Logo | leer lassen, sonst verlangt Google eine Prüfung |
   | Autorisierte Domain (zuerst) | `dennis1402.github.io` |
   | Startseite | `https://dennis1402.github.io/Zweitalbum/` |
   | Datenschutzerklärung | `https://dennis1402.github.io/Zweitalbum/datenschutz.html` |

4. Unter **[Zielgruppe](https://console.cloud.google.com/auth/audience)** auf **App veröffentlichen** tippen. Im Status „Test“ läuft die Anmeldung nach 7 Tagen ab.
5. Unter **[Clients](https://console.cloud.google.com/auth/clients)** einen Client vom Typ **TVs and Limited Input devices** erstellen und die JSON-Datei herunterladen. Sie wird bei der Einrichtung ausgewählt und **gehört niemals in dieses Repository**.

Wer das Projekt kopiert, braucht eigene Seiten und eigene Zugangsdaten.

## Gut zu wissen

- Neue Fotos werden erkannt, sobald Immich sein nächstes Datenbank-Backup macht (Standard: nachts um 2 Uhr).
- Ein anderes Ablageformat gilt auch für bereits Gesichertes. Die Dateien werden in Drive verschoben.
- Was in Immich gelöscht wird, bleibt in Drive. Was in Drive gelöscht wird, wird wieder hochgeladen, solange es in Immich existiert.
- Papierkorb und gesperrter Ordner von Immich werden nicht gesichert. Ihre Zahl steht auf der Statusseite.
- Ändert sich ein Original, wird die neue Fassung zusätzlich gesichert. Die alte bleibt als „frühere Fassung“ in Drive.
- Fehlen in einem neuen Immich-Backup auffällig viele Dateien, gilt die bisherige Liste weiter, bis du die neue bestätigst.
- Löscht oder ersetzt Zweitalbum eine beschädigt angekommene eigene Kopie, landet sie im Papierkorb von Drive. Endgültig gelöscht wird nie etwas.
- Alben, Personen und Benutzer lassen sich nur mit der Option „Datenbank mitsichern“ wiederherstellen.
- „Übersprungen (im Foto enthalten)“ sind Videoteile von Android Motion Photos. Sie stecken unverändert im gesicherten Foto.
- Google erlaubt 750 GB Upload pro Tag.
- Die App antwortet nur auf Adressen aus dem Heimnetz: IP-Adressen, kurze Namen wie `truenas` und Namen auf `.local`, `.lan`, `.home`, `.internal`, `.home.arpa` oder `.fritz.box`. Nutzt du einen anderen Namen, zum Beispiel eine eigene Domain oder `….ts.net`, ergänze ihn in der YAML beim Dienst `zweitalbum`: `environment: {ALLOWED_HOSTS: "fotos.example.de"}`. Mehrere Namen trennt ein Leerzeichen.
- Passwort vergessen: App löschen und neu installieren. Vorhandene Dateien in Drive werden wiedererkannt.

## Wiederherstellen

Einzelne Fotos lädst du einfach aus Google Drive herunter. Für einen kompletten Neuaufbau von Immich mit Alben und Personen muss „Datenbank mitsichern“ eingeschaltet gewesen sein:

1. Den Ordner `Immich Backup` aus Google Drive herunterladen und entpacken.
2. [`tools/restore.py`](tools/restore.py) auf einem Rechner mit Python ausführen. Es erkennt jede Datei an ihrer Prüfsumme und legt sie dorthin, wo Immich sie erwartet:

   ```
   python3 restore.py "Immich Backup/Datenbank/immich-db-backup-….sql.gz" "Immich Backup" /mnt/tank/immich-neu
   ```

3. Das Datenbank-Backup in den Unterordner `backups` des neuen Ordners legen, Immich damit neu installieren und auf der Willkommensseite **Restore from backup** wählen. Vorschaubilder lassen sich danach in Immich neu erzeugen. Einzelheiten stehen in der [Anleitung von Immich](https://docs.immich.app/administration/backup-and-restore).

In Drive liegen bis zu drei Stände der Datenbank aus den letzten drei Monaten. Externe Bibliotheken ordnet das Werkzeug nicht zu, listet sie aber auf. Profilbilder der Immich-Benutzer sichert Zweitalbum nicht.

**Tipp:** Probiere das einmal mit ein paar Fotos aus, bevor du dich darauf verlässt.

## Sicherheit

Schutzmaßnahmen und Grenzen stehen in [SECURITY.md](SECURITY.md). Das Wichtigste: nur im Heimnetz verwenden und Port 30490 nicht ins Internet freigeben.

## Entwicklung

Der Code liegt in [`app/`](app), die Tests in [`tests/`](tests). `zweitalbum.py` ist der Einstieg:

| Modul | Aufgabe |
|---|---|
| `config.py` | Version, feste Werte, Umgebung |
| `store.py` | eigene SQLite-Datenbank, gemeinsamer Zustand, Log |
| `drive.py` | Google-Anmeldung und Google Drive |
| `immich.py` | Datenordner, Datenbank-Backups und Originale lesen |
| `sync.py` | Abgleich, Hochladen, Nachprüfen |
| `web.py`, `page.html` | Weboberfläche |

Die Tests bilden Google nach und brauchen kein Konto:

```
python3 tests/test_units.py      # Bausteine und Gleichzeitiges
python3 tests/test_app.py        # Einrichtung und Alltag
python3 tests/test_backup.py     # Störungen, Abstürze, beschädigte Daten, Update
python3 tests/test_security.py   # Angriffe auf die Weboberfläche und den Dateizugriff
python3 tests/test_ci.py         # Veröffentlichen: welche Tags sich bewegen dürfen
python3 tests/measure.py 500000  # Zeit und Speicher bei einer großen Mediathek
mypy                             # Typen, Einstellungen in mypy.ini
```

Vorschläge (Pull Requests) werden gebaut und geprüft, aber nie veröffentlicht. Jede Änderung an `main` durchläuft dieselben Prüfungen und erscheint danach als `ghcr.io/dennis1402/zweitalbum`:

| Tag | Bedeutung |
|---|---|
| `2.1.2` | genau diese Version, wird nie überschrieben |
| `2.1.2-20261228` | dieselbe Version, an diesem Tag mit aktuellen Debian-Paketen neu gebaut, wird nie überschrieben |
| `2` | der neueste Stand von Version 2, steht in `truenas.yaml` |
| `latest` | der neueste Stand überhaupt |
| `1` | letzter Stand von Version 1, wird nicht mehr verändert |

Wer den Code in `app/` ändert, muss `VERSION` in `app/config.py` erhöhen, sonst wird nicht veröffentlicht. Bei einer neuen Hauptversion gehört ihr Tag auch in beide `image:`-Zeilen von `truenas.yaml`. Ein älterer Stand legt sich nie über einen neueren. Nicht veröffentlicht wird auch, wenn es für ein Paket im Image ein Sicherheitsupdate gibt, das darin fehlt, außer Debian stuft die Lücke als „low“ oder „medium“ ein.

Das Grundimage ist im `Dockerfile` auf einen Digest festgelegt, Dependabot schlägt neue Stände vor. Der wöchentliche Neubau holt die Sicherheitsupdates von Debian unabhängig davon über `apt`. GitHub schaltet den wöchentlichen Lauf nach 60 Tagen ohne Aktivität ab. Er lässt sich unter **Actions** wieder einschalten.
