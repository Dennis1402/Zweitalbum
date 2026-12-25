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
3. `http://TRUENAS-IP:30490` öffnen und einrichten: Immich-Ordner und Ablage auswählen, Google-Zugangsdaten eintragen, Passwort festlegen. Das geht nur in der ersten Stunde nach dem Start und nur in dem Browser, der die Seite zuerst geöffnet hat. Danach die App neu starten.
4. Den angezeigten Code bei Google eingeben. Ab dann läuft alles von selbst.

**Bereits eine frühere Version installiert?** Bei der App auf **Edit** gehen und den ganzen Inhalt durch `truenas.yaml` ersetzen. Einstellungen, Google-Anmeldung und Sicherungsstand bleiben erhalten.

**Updates:** App stoppen und wieder starten, dabei wird die neueste Version geholt. TrueNAS zeigt Updates auch von selbst an, sucht aber nur einmal am Tag danach. Wer Updates lieber selbst auslöst, trägt in der YAML statt `:1` eine feste Version ein, zum Beispiel `:1.2.0`. Diese ändert sich nie, bekommt aber auch keine Sicherheitsupdates.

**Nach dem Update von 1.1.0 auf 1.2.0** einmal neu mit dem Passwort anmelden. Nichts wird neu hochgeladen. Zweitalbum vergleicht im Leerlauf nach und nach alle bisherigen Sicherungen mit den Originalen, höchstens 100 GB pro Tag. Der Fortschritt steht auf der Statusseite unter „Mit dem Original verglichen“.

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

Der Code liegt in [`app/`](app), die Tests in [`tests/`](tests). Sie bilden Google nach und brauchen kein Konto:

```
python3 tests/test_app.py        # Einrichtung und Alltag
python3 tests/test_backup.py     # Störungen, Abstürze, beschädigte Daten, Update
python3 tests/test_security.py   # Angriffe auf die Weboberfläche und den Dateizugriff
python3 tests/measure.py 500000  # Zeit und Speicher bei einer großen Mediathek
```

Vorschläge (Pull Requests) werden gebaut und geprüft, aber nie veröffentlicht. Jede Änderung an `main` durchläuft dieselben Prüfungen und erscheint danach als `ghcr.io/dennis1402/zweitalbum`:

| Tag | Bedeutung |
|---|---|
| `1.2.0` | genau diese Version, wird nie überschrieben |
| `1.2.0-20261228` | dieselbe Version, an diesem Tag mit aktuellen Debian-Paketen neu gebaut |
| `1`, `latest` | der jeweils neueste Stand |

Wer den Code in `app/` ändert, muss dort `VERSION` erhöhen, sonst wird nicht veröffentlicht. Der wöchentliche Neubau bringt Sicherheitsupdates von Debian. GitHub schaltet den wöchentlichen Lauf nach 60 Tagen ohne Aktivität ab. Er lässt sich unter **Actions** wieder einschalten.
