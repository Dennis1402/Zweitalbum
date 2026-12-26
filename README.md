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

In `truenas.yaml` steht eine feste Version. Neues läuft deshalb erst, wenn du es willst:

1. Die neueste Version auf der [Paketseite](https://github.com/Dennis1402/Zweitalbum/pkgs/container/zweitalbum) nachsehen. Tags mit Datum wie `2.0.0-20261228` enthalten dieselbe Version mit den Sicherheitsupdates von Debian bis zu diesem Tag.
2. In TrueNAS bei der App auf **Edit** gehen, den Tag in **beiden** `image:`-Zeilen ersetzen und speichern. TrueNAS lädt das neue Image und startet die App neu.

Einmal im Monat genügt normalerweise. TrueNAS meldet Updates bei einer festen Version nicht von selbst. Zurück geht es genauso mit dem vorherigen Tag, solange die erste Ziffer gleich bleibt.

Wer ganz sichergehen will, hängt den Digest an, zum Beispiel `:2.0.0-20261228@sha256:…`. Dann läuft genau dieses Image, selbst wenn jemand den Tag austauschen könnte. Die fertige Zeile steht nach jeder Veröffentlichung unter **Actions** in der Zusammenfassung des Laufs.

**Von Version 1 auf 2:** Den ganzen Inhalt durch die neue `truenas.yaml` ersetzen, nur den Tag zu ändern genügt nicht. Zweitalbum läuft jetzt ohne Root, und der kleine Dienst `rechte` übergibt beim Start den App-Speicher an den neuen Benutzer. Er beendet sich danach, das ist normal. Wer noch `:1` eingetragen hat, bleibt auf Version 1 und bekommt keine Updates mehr. Hast du die `volumes`-Zeile enger gefasst, übernimm sie wieder.

**Nach dem Update von 1.1.0 auf 1.2.0** einmal neu mit dem Passwort anmelden. Nichts wird neu hochgeladen. Zweitalbum vergleicht im Leerlauf nach und nach alle bisherigen Sicherungen mit den Originalen, höchstens 100 GB pro Tag. Der Fortschritt steht auf der Statusseite unter „Mit dem Original verglichen“.

### Leserechte

Zweitalbum läuft als Benutzer `568:568`. Das ist `apps`, unter dem TrueNAS auch Immich normalerweise betreibt. Meist ist deshalb nichts zu tun. Meldet die App „Kein Leserecht“ oder findet sie Immich nicht, gehören die Dateien jemand anderem. Den Besitzer zeigt in der TrueNAS-Shell `ls -ln /mnt/tank/immich` (Pfad anpassen):

| Lage | Änderung in der YAML |
|---|---|
| Alle Dateien gehören einem anderen Benutzer, zum Beispiel `3000:3000` | In beiden Zeilen mit `568:568` stattdessen `3000:3000` eintragen |
| Nur eine Gruppe darf lesen, zum Beispiel `3001` | Beim Dienst `zweitalbum` die Zeile `group_add: ["3001"]` ergänzen |
| Verschiedene Besitzer oder nur Root darf lesen | In beiden Zeilen `0:0` eintragen und beim Dienst `zweitalbum` die Zeile `cap_add: [DAC_READ_SEARCH]` ergänzen |

Der letzte Fall entspricht Version 1: Die App darf dann alles unter `/mnt` lesen, aber weiterhin nichts ändern. Nimm ihn nur, wenn die anderen nicht passen.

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
python3 tests/measure.py 500000  # Zeit und Speicher bei einer großen Mediathek
mypy                             # Typen, Einstellungen in mypy.ini
```

Vorschläge (Pull Requests) werden gebaut und geprüft, aber nie veröffentlicht. Jede Änderung an `main` durchläuft dieselben Prüfungen und erscheint danach als `ghcr.io/dennis1402/zweitalbum`:

| Tag | Bedeutung |
|---|---|
| `2.0.0` | genau diese Version, wird nie überschrieben |
| `2.0.0-20261228` | dieselbe Version, an diesem Tag mit aktuellen Debian-Paketen neu gebaut, wird nie überschrieben |
| `2`, `latest` | der jeweils neueste Stand |

Wer den Code in `app/` ändert, muss `VERSION` in `app/config.py` erhöhen und dieselbe Version in `truenas.yaml` eintragen, sonst wird nicht veröffentlicht. Dasselbe gilt, wenn es für ein Paket im Image ein Sicherheitsupdate gibt, das darin fehlt, außer Debian stuft die Lücke als „low“ oder „medium“ ein.

Das Grundimage ist im `Dockerfile` auf einen Digest festgelegt, Dependabot schlägt neue Stände vor. Der wöchentliche Neubau holt die Sicherheitsupdates von Debian unabhängig davon über `apt`. GitHub schaltet den wöchentlichen Lauf nach 60 Tagen ohne Aktivität ab. Er lässt sich unter **Actions** wieder einschalten.
