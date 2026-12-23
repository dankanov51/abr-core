# 5. Backup-Jobs

[Zurück: Windows-Rechner](04-windows-agent.md) · [Inhalt](README.md) · [Weiter: Wiederherstellung](06-wiederherstellung.md)

Ein Backup-Job legt fest, was gesichert wird, wohin, wann und wie lange die Backups bleiben. Unter **Backup** gibt es dafür
mehrere Schaltflächen:

| Schaltfläche | Wofür |
| --- | --- |
| **Add backup job** | VMs einer Umgebung, auf Wunsch zusätzlich Windows-Rechner |
| **Add Group Backup** | Mehrere Geräte in einem Plan, VMs und Windows-Rechner gemischt |
| **Add Windows file backup** | Nur Ordner von Windows-Rechnern |
| **Add backup copy job** | Kopie vorhandener Backups in ein zweites Repository |
| **Add configuration backup job** | Konfiguration des SYS-PROTECT-Servers, siehe [Betrieb](07-betrieb.md#den-server-selbst-sichern) |

## Job anlegen

1. **Backup > Add backup job** öffnen. Ein Repository muss bereits vorhanden sein.
2. Einen Namen vergeben und die VMs wählen.
3. Unter **Select backup repository** das Ziel wählen.
4. Unter **Backup mode** den [Modus](#backup-modi) wählen.
5. Unter **Set a schedule** festlegen, wann der Job läuft. Es gilt die Uhrzeit des Servers.
6. Unter **Set retention** festlegen, wie viele Tage die Backups bleiben. Vorgabe sind 14 Tage.
7. Mit **Create job** speichern oder mit **Create & run now** gleich starten.

Ein Job lässt sich auch ohne Geräte speichern. Er läuft dann erst, wenn Sie über **Edit** Geräte hinzugefügt haben.

Den Verlauf sehen Sie unter **Activity**.

## Backup-Modi

| Modus | Was ein Lauf sichert | Für die Wiederherstellung nötig | Platzbedarf |
| --- | --- | --- | --- |
| **Full** | Alles, jedes Mal | Dieses Backup | Am größten |
| **Incremental** | Änderungen seit dem vorherigen Backup | Das letzte Full und alle Incrementals danach | Am kleinsten |
| **Differential** | Änderungen seit dem letzten Full | Das letzte Full und dieses Differential | Wächst bis zum nächsten Full |

Der erste Lauf ist immer ein Full. Ein geänderter Modus gilt ab dem nächsten Lauf.

> **Planen Sie bei Incremental weitere Full-Backups ein.** Sonst braucht das neueste Backup alle früheren. SYS-PROTECT kann
> dann nie etwas löschen, und das Repository wächst immer weiter. In einem neuen Job sind weitere Full-Backups
> ausgeschaltet.

Ein bewährter Anfang ist **Incremental** täglich und einmal pro Woche ein Full:

- **Bei VMs** unter **Full backups** einschalten: **Active full backup** liest die VM neu ein.
  **Synthetic full backup** fügt vorhandene Backups im Repository zu einem neuen Full zusammen. Kann das Repository das
  nicht, sagt es das Formular.
- **Bei Windows-Rechnern** unter **New full backup every** eine Anzahl Tage eintragen, zum Beispiel 7.

## Aufbewahrung

- Für **VMs** zählen Tage. Ein altes Backup bleibt, solange ein neueres darauf aufbaut.
- Für **Windows-Rechner** zählt die Anzahl der Backups je Rechner.
- Aufgeräumt wird am Ende eines Laufs. Läuft ein Job nicht, wird nichts gelöscht.
- **Always keep the newest full backups** behält je VM die neuesten Full-Backups, egal wie alt sie sind. Die Vorgabe ist
  aus. Wir empfehlen mindestens 1.
- **GFS long-term retention** behält zusätzlich Wochen-, Monats- und Jahresstände.

## Group Backup

Ein Group Backup sichert mehrere Geräte nach einem gemeinsamen Plan. Zeitplan, Repository und Backup-Modus gelten für alle.
Geräte können Sie jederzeit hinzufügen oder entfernen.

![Formular Edit Group Backup mit VMs und Windows-Rechnern](bilder/group-backup.png)

- Alle VMs eines Plans müssen aus derselben Umgebung kommen, zum Beispiel aus einem vCenter. Für weitere Umgebungen legen
  Sie einen zweiten Plan an.
- Von Windows-Rechnern werden Ordner gesichert. Die gewählten Ordner und Ausnahmen gelten für alle Rechner des Plans.
- Für die Dateien ist **New full backup every** auf 7 Tage voreingestellt. Weitere Full-Backups der VMs schalten Sie
  getrennt davon ein.
- Jedes Gerät bekommt eigene Backups und ein eigenes Ergebnis. Backups eines entfernten Windows-Rechners bleiben erhalten.

## Verschlüsselung

Unter **Advanced settings > Encryption (AES-256)** verschlüsseln Sie die VM-Backups eines Jobs.

> **Bewahren Sie den Schlüssel außerhalb des Servers auf.** Er wird später nicht mehr angezeigt. Sind Server und
> Schlüssel verloren, lassen sich diese Backups nicht wiederherstellen.

Dateien von Windows-Rechnern werden nicht verschlüsselt.

## Konsistenz laufender VMs

Vor dem Backup bittet SYS-PROTECT das Gastsystem, seine Daten vollständig auf die Festplatte zu schreiben. Bei Hyper-V
geschieht das über den Integrationsdienst **Sicherung (Volumeschattenkopie)**, bei VMware über die VMware Tools und bei
Proxmox über den QEMU Guest Agent. Gelingt es nicht, schlägt das Backup in der Vorgabe fehl. Mit **Crash-consistent backup
if quiescing fails** läuft es stattdessen mit einer Warnung weiter; der Stand entspricht dann einem Stromausfall. Bei
Proxmox gibt es diese Option nicht.
