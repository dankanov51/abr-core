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

Der Agent akzeptiert genau das Zertifikat, das der Server bei der Installation des Agents hatte. Ändert es sich, erreicht
der Agent den Server nicht mehr und erscheint als offline. Das passiert,

- wenn Sie unter **Settings > Security** ein anderes Zertifikat einspielen,
- wenn sich die IP-Adresse des Servers ändert und er sein selbst erstelltes Zertifikat verwendet,
- wenn der Server sein selbst erstelltes Zertifikat automatisch erneuert, etwa ein Jahr nach der Installation.

Abhilfe: Deinstallieren Sie den Agent auf dem Rechner, laden Sie unter **Download agent** eine neue Datei und installieren
Sie diese. Der Rechner behält seinen Platz im Inventory.

## Agent entfernen

Entfernen Sie den Rechner im Inventory und deinstallieren Sie danach das Programm unter Windows. Nur im Inventory entfernt,
bleibt der Agent installiert, kann aber nichts mehr senden.

Protokoll des Agents auf dem Rechner: `C:\ProgramData\AltaStor\Agent\agent.log`

Details: [WindowsAgent.md](../WindowsAgent.md) (Englisch).
