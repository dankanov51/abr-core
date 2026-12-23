# SYS-PROTECT Dokumentation

SYS-PROTECT sichert virtuelle Maschinen von Hyper-V, VMware und Proxmox VE sowie Dateien von Windows-Rechnern und stellt
sie wieder her. Diese Dokumentation richtet sich an Administratoren, die SYS-PROTECT installieren und betreiben.

Die Web-Konsole ist auf Englisch. Menüpunkte und Schaltflächen stehen hier deshalb so, wie sie dort heißen, zum Beispiel
**Add repository**.

Stand: Version 26.12.3

## Inhalt

1. [Installation](01-installation.md): Voraussetzungen, Installation mit einem Befehl, erste Anmeldung
2. [Repositories](02-repositories.md): wo die Backups liegen, NAS und SMB2, S3
3. [Umgebungen verbinden](03-umgebungen.md): Hyper-V, VMware vCenter und ESXi, Proxmox VE
4. [Windows-Rechner](04-windows-agent.md): Agent installieren und Dateien sichern
5. [Backup-Jobs](05-backup-jobs.md): Backup-Modi, Zeitplan, Aufbewahrung, Group Backup
6. [Wiederherstellung](06-wiederherstellung.md): ganze VMs, einzelne Dateien, Windows-Rechner
7. [Betrieb](07-betrieb.md): Updates, Sicherung des Servers selbst, Benachrichtigungen, Benutzer
8. [Fehlerbehebung](08-fehlerbehebung.md): häufige Meldungen und was zu tun ist

## In sieben Schritten zum ersten Backup

1. [Server installieren](01-installation.md) auf einem frischen Debian 13.
2. Anmelden und das Passwort ändern.
3. Unter **Repositories** ein [Repository](02-repositories.md) hinzufügen, am besten auf einem NAS.
4. Unter **Inventory** die [Umgebung verbinden](03-umgebungen.md) oder den [Windows-Agent](04-windows-agent.md)
   installieren.
5. Unter **Backup** einen [Job anlegen](05-backup-jobs.md) und einmal mit **Run now** starten.
6. Unter **Restore** eine [Wiederherstellung testen](06-wiederherstellung.md), bei einer VM unter neuem Namen.
7. [Benachrichtigungen](07-betrieb.md#benachrichtigungen) und eine
   [Sicherung der Konfiguration](07-betrieb.md#den-server-selbst-sichern) einrichten.

## So hängt es zusammen

| Quelle | Wer liest die Daten | Weg in das Repository |
| --- | --- | --- |
| Hyper-V | Der Hyper-V-Host, mit einem Programm, das der Server mitbringt | Der Host schreibt selbst in das Repository |
| VMware | Der SYS-PROTECT-Server | Der Server schreibt in das Repository |
| Proxmox VE | Der Proxmox-Knoten, mit dem Paket `abr-pve-backup` | Der Knoten schreibt selbst in das Repository |
| Windows-Rechner | Der SYS-PROTECT-Agent auf dem Rechner | Über den Server in das Repository |

Hyper-V-Hosts und Proxmox-Knoten müssen das Repository deshalb selbst erreichen, nicht nur der Server.

## Vor dem produktiven Einsatz

SYS-PROTECT ist in dieser Form neu. Noch nicht mit echten Systemen nachgewiesen sind:

- Backup und Wiederherstellung mit den Backup-Modi und mit Group Backup auf Hyper-V, VMware und Proxmox VE
- SMB-Repositories auf einem echten NAS (geprüft wurde mit Samba-Freigaben)

Testen Sie deshalb in Ihrer Umgebung ein vollständiges Backup, ein weiteres im gewählten Modus und eine Wiederherstellung,
bevor Sie sich darauf verlassen. Lassen Sie eine vorhandene Datensicherung so lange parallel weiterlaufen.

## Support

Fragen und Fehlermeldungen: [support@syslink.at](mailto:support@syslink.at). Was wir zur Analyse brauchen, steht unter
[Fehlerbehebung](08-fehlerbehebung.md#support-kontaktieren).

Ausführliche technische Unterlagen auf Englisch liegen im [übergeordneten Ordner](..).

SYS-PROTECT basiert auf [AltaStor](https://altastor.com), ist aber davon unabhängig. Siehe [NOTICE](../../NOTICE) und
[LICENSE](../../LICENSE).
