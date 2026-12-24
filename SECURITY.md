# Sicherheit

## Was geschützt ist

- **Deine Originale:** `/mnt` ist nur lesend eingebunden. Der Container hat außer dem Leserecht keine Sonderrechte, und sein eigenes Dateisystem ist schreibgeschützt.
- **Google Drive:** Angefragt wird nur `drive.file`. Damit sieht die App nur Dateien, die sie selbst angelegt hat oder die du ihr ausdrücklich freigibst.
- **Token und Fotos:** Die App sendet nur an `oauth2.googleapis.com` und `www.googleapis.com`, immer verschlüsselt, und folgt keinen Umleitungen. Es gibt keinen Server dazwischen, keine Statistik und keine Werbung.
- **Die Weboberfläche:** Passwort (gespeichert als PBKDF2-Hash), gebremste Anmeldeversuche, Schutz vor fremden Webseiten und eingeschleustem Skript. Die Einrichtung ohne Passwort ist nur in der ersten Stunde nach dem Start und nur über eine Heimnetz-Adresse möglich.
- **Das Image:** Es enthält nur signierte Debian-Pakete und den Code aus diesem Repository. GitHub veröffentlicht es erst, wenn alle Tests bestanden sind.

## Was du wissen musst

- **Nur im Heimnetz verwenden.** Die Seite nutzt HTTP. Passwort und Client-Schlüssel gehen beim Eingeben unverschlüsselt durch dein Netz. Gib Port 30490 nicht im Router frei. Von unterwegs geht es über ein VPN.
- **Google-Token und Client-Schlüssel liegen unverschlüsselt** im App-Speicher (`/data/state.db`). Nur Root auf dem TrueNAS kann sie lesen. Wer Kopien oder Snapshots des App-Speichers bekommt, kann es auch.
- **Die App kann alles unter `/mnt` lesen,** damit sie Immich selbst findet. Wer das einschränken will, ersetzt in `truenas.yaml` den Eintrag `/mnt:/host:ro` durch den Immich-Ordner, zum Beispiel `/mnt/tank/immich:/host/tank/immich:ro`.
- **In Google Drive liegen die Dateien ohne zusätzliche Verschlüsselung.** Das gilt auch für die Immich-Datenbank, falls du sie mitsicherst.

## Zugang entziehen

In der App unter Einstellungen das Google-Konto trennen oder im [Google-Konto](https://myaccount.google.com/connections) den Zugriff entfernen.

## Problem melden

Bitte ein Issue anlegen, aber **ohne** Passwörter, Token, Client-Schlüssel oder private Dateinamen.
