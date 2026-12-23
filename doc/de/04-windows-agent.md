# 4. Windows-Rechner

[Zurück: Umgebungen verbinden](03-umgebungen.md) · [Inhalt](README.md) · [Weiter: Backup-Jobs](05-backup-jobs.md)

Der SYS-PROTECT-Agent sichert **Ordner und Dateien** von Windows 10, Windows 11 und Windows Server ab 2016. Er sichert kein
vollständiges System: Aus einem Agent-Backup lässt sich Windows nicht neu aufsetzen.

Der Agent baut alle Verbindungen selbst auf, über HTTPS (Port 443) zum Server. Auf dem Windows-Rechner muss kein Port
offen sein, und der Server speichert keine Windows-Zugangsdaten.

## Agent installieren

1. Öffnen Sie die Web-Konsole über die Adresse, unter der auch die Windows-Rechner den Server erreichen. Diese Adresse
   wird in den Agent eingetragen.
2. **Inventory > Windows Client / Server > Download agent** öffnen und **Download abr-agent.msi** anklicken.
3. Die Datei auf dem Windows-Rechner doppelklicken.
4. Nach etwa 30 Sekunden erscheint der Rechner im Inventory.

Die Datei gilt für beliebig viele Rechner, bis die Anmeldung nach sieben Tagen abläuft. Geben Sie sie nicht weiter, denn
wer sie hat, kann in dieser Zeit Rechner anmelden.

**Softwareverteilung (GPO, Intune, Skript):** Im selben Fenster finden Sie unter **Software deployment** die neutrale
MSI-Datei und den fertigen `msiexec`-Befehl.

**Agent aktualisieren:** Laden Sie die neue Datei herunter und installieren Sie sie über die alte Version. Rechner und Jobs
bleiben erhalten. Ein Update des Servers aktualisiert die Agents nicht.

| Funktion | Agent ab Version |
| --- | --- |
| Dateien auf den Rechner zurückschreiben | 1.2.0 |
| Incremental und Differential | 1.3.0 |
| Neues Zertifikat und neue Adresse des Servers | 1.4.0 |

## Dateien sichern

1. **Backup > Add Windows file backup** öffnen.
2. Unter **Windows machines** einen oder mehrere Rechner wählen.
3. Unter **Folders to back up** einen vollständigen Pfad pro Zeile angeben, zum Beispiel `C:\Users` oder `D:\Data`. Ein
   ganzes Laufwerk ist `D:\`.
4. Unter **Exclusions** weglassen, was nicht gebraucht wird: `*.tmp` gilt überall, `C:\Users\*\AppData` nur an dieser
   Stelle.
5. Repository, [Backup-Modus](05-backup-jobs.md#backup-modi) und Anzahl der Backups wählen, die aufbewahrt werden. Ohne
   Änderung läuft der Job täglich um 22:00 Uhr und behält 14 Backups.

Der Rechner muss zur geplanten Zeit eingeschaltet sein. Meldet er sich 15 Minuten lang nicht, schlägt der Lauf fehl.

## Grenzen

- **Geöffnete Dateien:** Dateien, die ein Programm exklusiv geöffnet hält, werden übersprungen und als Warnung gemeldet.
  Das betrifft zum Beispiel geöffnete Outlook-PST-Dateien und laufende Datenbanken. Der Agent nutzt noch keine
  Schattenkopien (VSS).
- **OneDrive:** Dateien, die nur in der Cloud liegen, werden übersprungen.
- **Verschlüsselung:** Dateien aus Agent-Backups liegen unverschlüsselt im Repository, auch wenn der Job seine VM-Backups
  verschlüsselt. Schützen Sie den Zugriff auf die Freigabe entsprechend.

## Wenn sich das Zertifikat des Servers ändert

**Agents ab Version 1.4.0** arbeiten weiter, ohne dass Sie etwas tun müssen: wenn der Server sein Zertifikat erneuert, wenn
Sie unter **Settings > Security** ein anderes einspielen und auch, wenn ein Rechner dabei ausgeschaltet war. Der Agent
übernimmt ein neues Zertifikat nur, wenn der Server mit seinem eigenen Schlüssel beweist, dass es zu ihm gehört.

**Ältere Agents** akzeptieren nur das Zertifikat, das der Server bei ihrer Installation hatte. Im Inventory steht bei ihnen
**Agent update needed**. So stellen Sie sie um:

1. Aktualisieren Sie zuerst den [Server](07-betrieb.md#updates).
2. Laden Sie unter **Inventory > Windows Client / Server > Download agent** die neue Datei herunter.
3. Installieren Sie sie auf jedem dieser Rechner über die alte Version. Deinstallieren ist nicht nötig. Rechner, Jobs und
   Backups bleiben erhalten.

Das funktioniert auch bei Rechnern, die wegen eines neuen Zertifikats schon offline sind. Bei einer Softwareverteilung
verwenden Sie den Befehl aus demselben Fenster.

Solange im Inventory ältere Agents stehen, schiebt der Server die Erneuerung seines selbst erstellten Zertifikats auf,
höchstens bis sieben Tage vor dem Ablauf. Ein Zertifikat, das Sie selbst einspielen, gilt dagegen sofort. Aktualisieren Sie
vorher alle Agents.

## Wenn sich die Adresse des Servers ändert

Der Agent verwendet die Adresse, unter der die Web-Konsole beim Herunterladen geöffnet war. Am besten ist ein DNS-Name wie
`https://backup.firma.local`: Bei einem Umzug ändern Sie nur den DNS-Eintrag.

Erreicht ein Agent ab 1.4.0 den Server dort nicht mehr, versucht er die Namen und IP-Adressen, die der Server ihm zuletzt
genannt hat. Eine ganz neue IP-Adresse kann er nur kennen, wenn der Name des Servers im DNS steht oder der Server eine
Zeit lang beide Adressen hatte. Lassen Sie bei einem Wechsel deshalb die alte Adresse einen Tag lang zusätzlich
eingerichtet.

Findet ein Agent den Server nicht, tragen Sie die neue Adresse auf dem Rechner als Administrator ein, einzeln oder per
Gruppenrichtlinie. Nach spätestens etwa zehn Minuten meldet er sich wieder:

```
reg add HKLM\SOFTWARE\AltaStor\Agent /v Server /d https://NEUE-ADRESSE /f
```

Bei einem älteren Agent installieren Sie die neue Datei darüber.

## Agent entfernen

Entfernen Sie den Rechner im Inventory und deinstallieren Sie danach das Programm unter Windows. Nur im Inventory entfernt,
bleibt der Agent installiert, kann aber nichts mehr senden.

Protokoll des Agents auf dem Rechner: `C:\ProgramData\AltaStor\Agent\agent.log`

Details: [WindowsAgent.md](../WindowsAgent.md) (Englisch).
