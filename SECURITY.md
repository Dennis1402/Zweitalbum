# Sicherheit

## Was geschützt ist

- **Deine Originale:** `/mnt` ist nur lesend eingebunden. Die App läuft ohne Root und ohne Sonderrechte als Benutzer `568` (`apps`), und das Dateisystem des Containers ist schreibgeschützt. Nur der Hilfsdienst `rechte` läuft beim Start kurz als Root. Er übergibt den App-Speicher an diesen Benutzer, hat kein Netz und sieht `/mnt` nicht. Gehören die Immich-Dateien jemand anderem, läuft die App am besten unter dessen Benutzernummer oder bekommt mit `group_add` eine Gruppe, die lesen darf. Nur wenn beides nicht passt, läuft sie selbst als Root (`0:0`) mit dem Sonderrecht `DAC_READ_SEARCH`, siehe [Leserechte](README.md#leserechte). Sie darf dann alles unter `/mnt` lesen, aber weiterhin nichts ändern. Bei Benutzer `568` oder einem anderen ohne Root hätte dieses Sonderrecht keine Wirkung. Verknüpfungen, die aus dem Immich-Ordner oder aus dem Ordner der Datenbank-Backups hinausführen, werden abgelehnt. Dasselbe gilt für externe Bibliotheken, deren aufgelöster Pfad unter `.ix-apps` liegt. Sonderdateien wie Pipes werden nicht geöffnet.
- **Google Drive:** Angefragt wird nur `drive.file`. Damit sieht die App nur Dateien, die sie selbst angelegt hat oder die du ihr ausdrücklich freigibst.
- **Token und Fotos:** Die App sendet nur an `oauth2.googleapis.com` und `www.googleapis.com`, immer verschlüsselt und mit geprüftem Zertifikat. Umleitungen und Proxys ignoriert sie. Es gibt keinen Server dazwischen, keine Statistik und keine Werbung.
- **Die Weboberfläche:**
  - Das Passwort ist als PBKDF2-Hash gespeichert. Um es zu ändern, braucht man das bisherige.
  - Nach fünf falschen Versuchen muss das jeweilige Gerät warten, jedes Mal doppelt so lang, höchstens 15 Minuten.
  - Eine Anmeldung gilt 30 Tage und besteht aus Cookie und einem zweiten Schlüssel im Browser. Eines allein genügt nicht.
  - Die Einrichtung braucht einen zufälligen Einmalcode, der nur im App-Log steht. Ohne ihn lassen sich weder Passwort noch Immich-Ordner oder Google-Konto festlegen. Er gilt für eine Einrichtung und bis zum nächsten Start, und Raten wird gebremst. Außerdem geht die Einrichtung nur in der ersten Stunde nach dem Start, nur aus dem Heimnetz und nur in einem Browser zur selben Zeit.
  - Daten und Aktionen gibt es nur über eine Heimnetz-Adresse, auch nach der Einrichtung. Andere Namen lassen sich mit `ALLOWED_HOSTS` [freigeben](README.md#gut-zu-wissen).
  - Fremde Webseiten können keine Aktionen auslösen, und eingeschleuster Code wird vom Browser nicht ausgeführt.
- **Das Log** enthält nur Zahlen, Fehlerarten und bei fehlendem Leserecht die Nummern von Benutzer und Besitzer, keine Dateinamen, Adressen oder Zugangsdaten. Einzige Ausnahme ist der Einrichtungscode, der nach der Einrichtung wertlos ist.
- **Das Image** enthält nur signierte Debian-Pakete und den Code aus diesem Repository. Die genaue Stückliste liegt im Image unter `/usr/share/zweitalbum.cdx.json`. Veröffentlicht wird erst, wenn alle Tests bestanden sind und kein Sicherheitsupdate von Debian fehlt. Ausgenommen sind Lücken, die Debian als „low“ oder „medium“ einstuft.
- **Das Wiederherstellen:** `tools/restore.py` folgt keinen Verknüpfungen im heruntergeladenen Ordner.

## Was du wissen musst

- **Nur im Heimnetz verwenden.** Die Seite nutzt HTTP. Passwort und Client-Schlüssel gehen beim Eingeben unverschlüsselt durch dein Netz. Gib Port 30490 nicht im Router frei. Von unterwegs geht es über ein VPN.
- **Google-Token und Client-Schlüssel liegen unverschlüsselt** im App-Speicher (`/data/state.db` und der Kopie `state-kopie.db`). Lesen können sie nur Root auf dem TrueNAS und Programme, die unter demselben Benutzer wie die App laufen (normalerweise `568`) und an den App-Speicher kommen. Wer Kopien oder Snapshots des App-Speichers bekommt, kann es auch.
  Eine Verschlüsselung durch die App selbst würde daran nichts ändern: Sie muss ohne Eingabe starten können, der Schlüssel läge also daneben. Wirksam ist ein verschlüsseltes Dataset in TrueNAS.
- **Die App sieht alles unter `/mnt`, was ihr Benutzer (normalerweise `568`) lesen darf,** damit sie Immich selbst findet. Dazu gehören oft auch die Daten anderer Apps. Nach der Einrichtung reicht weniger: Unter „Einstellungen > Dateizugriff einschränken“ steht die passende Zeile für deine YAML.
- **In Google Drive liegen die Dateien ohne zusätzliche Verschlüsselung.** Das gilt auch für die Immich-Datenbank, falls du sie mitsicherst. Sie enthält Daten aller Immich-Benutzer.
- **Updates innerhalb von Version 2 kommen bei jedem Start der App.** In der YAML steht `:2` mit `pull_policy: always`. Das ist eine Abwägung:
  - *Dafür:* Sicherheitsupdates von Debian und Fehlerkorrekturen kommen an, ohne dass jemand daran denken muss. Allerdings erst beim nächsten Start: Eine App, die monatelang durchläuft, bleibt so lange auf dem alten Stand.
  - *Dagegen:* Du vertraust diesem GitHub-Konto dauerhaft. Wer es übernimmt, kann unter `:2` ein verändertes Image veröffentlichen, und deine App startet es beim nächsten Mal ungefragt. Es könnte dann alles lesen, was die App lesen darf, und ihr Google-Token verwenden. Die Prüfungen vor dem Veröffentlichen schützen vor Versehen, nicht vor einem übernommenen Konto.
  - *Wer das nicht will,* trägt in beiden `image:`-Zeilen eine feste Version mit Digest ein, siehe [Anleitung](README.md#updates). Dann ändert sich nichts ohne dich, aber auch Sicherheitsupdates musst du selbst eintragen.

  Eine neue Hauptversion kommt nie von selbst. Version 1 (`:1`) bekommt keine Updates mehr.

## Zugang entziehen

In der App unter Einstellungen das Google-Konto trennen oder im [Google-Konto](https://myaccount.google.com/connections) den Zugriff entfernen. Danach ist auch ein kopiertes Token wertlos.

## Problem melden

Sicherheitslücken bitte vertraulich melden, wenn unter **Security** der Knopf **Report a vulnerability** angeboten wird. Sonst ein Issue ohne Einzelheiten anlegen und um Kontakt bitten. In jedem Fall **ohne** Passwörter, Token, Client-Schlüssel oder private Dateinamen.
