# Sicherheit

## Was geschützt ist

- **Deine Originale:** `/mnt` ist nur lesend eingebunden. Der Container hat außer dem Leserecht keine Sonderrechte, und sein eigenes Dateisystem ist schreibgeschützt. Verknüpfungen, die aus dem Immich-Ordner hinausführen, werden abgelehnt.
- **Google Drive:** Angefragt wird nur `drive.file`. Damit sieht die App nur Dateien, die sie selbst angelegt hat oder die du ihr ausdrücklich freigibst.
- **Token und Fotos:** Die App sendet nur an `oauth2.googleapis.com` und `www.googleapis.com`, immer verschlüsselt und mit geprüftem Zertifikat. Umleitungen und Proxys ignoriert sie. Es gibt keinen Server dazwischen, keine Statistik und keine Werbung.
- **Die Weboberfläche:**
  - Das Passwort ist als PBKDF2-Hash gespeichert. Um es zu ändern, braucht man das bisherige.
  - Nach fünf falschen Versuchen muss das jeweilige Gerät warten, jedes Mal doppelt so lang, höchstens 15 Minuten.
  - Eine Anmeldung gilt 30 Tage und besteht aus Cookie und einem zweiten Schlüssel im Browser. Eines allein genügt nicht.
  - Die Einrichtung ohne Passwort geht nur in der ersten Stunde nach dem Start, nur aus dem Heimnetz und nur in dem Browser, der sie begonnen hat.
  - Fremde Webseiten können keine Aktionen auslösen, und eingeschleuster Code wird vom Browser nicht ausgeführt.
- **Das Log** enthält nur Zahlen und Fehlerarten, keine Dateinamen, Adressen oder Zugangsdaten.
- **Das Image** enthält nur signierte Debian-Pakete und den Code aus diesem Repository. Die genaue Stückliste liegt im Image unter `/usr/share/zweitalbum.cdx.json`. Veröffentlicht wird erst, wenn alle Tests bestanden sind.

## Was du wissen musst

- **Nur im Heimnetz verwenden.** Die Seite nutzt HTTP. Passwort und Client-Schlüssel gehen beim Eingeben unverschlüsselt durch dein Netz. Gib Port 30490 nicht im Router frei. Von unterwegs geht es über ein VPN.
- **Google-Token und Client-Schlüssel liegen unverschlüsselt** im App-Speicher (`/data/state.db` und der Kopie `state-kopie.db`). Nur Root auf dem TrueNAS kann sie lesen. Wer Kopien oder Snapshots des App-Speichers bekommt, kann es auch.
  Eine Verschlüsselung durch die App selbst würde daran nichts ändern: Sie muss ohne Eingabe starten können, der Schlüssel läge also daneben. Wirksam ist ein verschlüsseltes Dataset in TrueNAS.
- **Die App kann alles unter `/mnt` lesen,** damit sie Immich selbst findet. Nach der Einrichtung reicht weniger: Unter „Einstellungen > Dateizugriff einschränken“ steht die passende Zeile für deine YAML.
- **In Google Drive liegen die Dateien ohne zusätzliche Verschlüsselung.** Das gilt auch für die Immich-Datenbank, falls du sie mitsicherst. Sie enthält Daten aller Immich-Benutzer.
- **`:1` holt neue Versionen beim Start von selbst.** Das ist bequem, setzt aber voraus, dass dieses GitHub-Konto sicher ist. Eine feste Version steht in der [Anleitung](README.md#installieren).

## Zugang entziehen

In der App unter Einstellungen das Google-Konto trennen oder im [Google-Konto](https://myaccount.google.com/connections) den Zugriff entfernen. Danach ist auch ein kopiertes Token wertlos.

## Problem melden

Sicherheitslücken bitte vertraulich melden, wenn unter **Security** der Knopf **Report a vulnerability** angeboten wird. Sonst ein Issue ohne Einzelheiten anlegen und um Kontakt bitten. In jedem Fall **ohne** Passwörter, Token, Client-Schlüssel oder private Dateinamen.
