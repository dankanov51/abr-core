# 8. Fehlerbehebung

[Zurück: Betrieb](07-betrieb.md) · [Inhalt](README.md)

Die genaue Ursache steht meist im Protokoll des Laufs unter **Activity**.

## Installation

| Meldung | Lösung |
| --- | --- |
| `This processor does not show AVX` | Bei einer Hyper-V-VM den [Kompatibilitätsmodus](01-installation.md#voraussetzungen) des Prozessors ausschalten |
| `Port 443 is in use by …` | Ein anderer Webserver läuft. SYS-PROTECT braucht einen eigenen Server |
| `The server needs Debian 13` | Andere Versionen und Distributionen werden nicht unterstützt |
| `The server did not start within 180 seconds` | `systemctl status altastor-backup-server mongod` ansehen und die letzten Meldungen an den Support schicken |

## Repository auf einem NAS

| Meldung | Lösung |
| --- | --- |
| `/run/altastor-backup-mounts` fehlt | Fehler in Version 26.12.1 und 26.12.2. [Update](07-betrieb.md#updates) auf 26.12.3 oder neuer |
| `mount error 95` oder Hinweis auf fehlende SMB-3-Verschlüsselung | SMB 3 mit Verschlüsselung am NAS einschalten. Kann das Gerät das nicht: [SMB2](02-repositories.md#smb3-und-smb2) |
| Anmeldung abgelehnt | Benutzer, Passwort und Schreibrechte der Freigabe prüfen, bei Bedarf Domäne voranstellen (`FIRMA\backup`) |
| Verbindungstest klappt, Hyper-V-Backup nicht | Der Hyper-V-Host erreicht das NAS nicht. Port 445 vom Host zum NAS prüfen |

## Hyper-V

| Meldung | Lösung |
| --- | --- |
| `did not answer WinRM over HTTPS on port …` | [WinRM über HTTPS](03-umgebungen.md#microsoft-hyper-v) auf dem Host einrichten, Port 5986 in der Firewall prüfen |
| `The TLS certificate … was not trusted` | **Skip TLS verification** einschalten oder ein vertrauenswürdiges Zertifikat verwenden |
| `needs an elevated (administrator) process` | Das Konto ist auf diesem Knoten kein lokaler Administrator |
| `cannot open the repository share` | Konto der Freigabe und Port 445 vom Host zum Repository prüfen |
| `has only … free: too little for what the guest writes there` | Auf dem Laufwerk der VM Platz schaffen |
| `Application-consistent checkpoint … failed` | In der VM den Integrationsdienst für Sicherungen und die VSS-Writer prüfen (`vssadmin list writers`) |
| `is busy (MergingDisks)` | Ein Prüfpunkt wird noch zusammengeführt. Später erneut starten |

Mehr Meldungen stehen in [HyperVBackup.md](../HyperVBackup.md#troubleshooting) (Englisch).

## VMware

| Meldung | Lösung |
| --- | --- |
| `RestrictedVersion` | Der Host hat die [kostenlose ESXi-Lizenz](03-umgebungen.md#vmware-vcenter-und-esxi). Fügen Sie ihn als „VMware Standalone - SSH“ hinzu |
| `The VDDK transport is not available` | Unter **Settings > VMware** als **Default API** LibreVDDK wählen |

## Proxmox VE

| Meldung | Lösung |
| --- | --- |
| `has no abr-pve-backup package` | Das Paket fehlt auf dem Knoten, siehe [Proxmox VE](03-umgebungen.md#proxmox-ve) |

## Windows-Agent

| Problem | Lösung |
| --- | --- |
| Rechner erscheint nicht im Inventory | Ist die MSI-Datei abgelaufen (sieben Tage)? Erreicht der Rechner den Server auf Port 443? Meldungen stehen in `C:\ProgramData\AltaStor\Agent\agent.log` |
| `the server's certificate is not the one the agent was installed for` | [Zertifikat des Servers hat sich geändert](04-windows-agent.md#wenn-sich-das-zertifikat-des-servers-ändert): den aktuellen Agent über den alten installieren |
| **Agent update needed** im Inventory | Der Agent ist älter als 1.4.0 und verliert beim nächsten neuen Zertifikat die Verbindung. [Aktualisieren](04-windows-agent.md#wenn-sich-das-zertifikat-des-servers-ändert) |
| Agents offline, seit der Server eine neue IP-Adresse hat | [Adresse des Servers hat sich geändert](04-windows-agent.md#wenn-sich-die-adresse-des-servers-ändert) |
| Jeder Lauf ist ein Full, obwohl Incremental gewählt ist | Der Agent ist älter als 1.3.0. [Aktualisieren](04-windows-agent.md#agent-installieren) |
| Lauf endet mit Warnungen | Geöffnete Dateien wurden übersprungen, siehe [Grenzen](04-windows-agent.md#grenzen) |

## Ein Job läuft nicht

- Hat der Job Geräte? Ein Job ohne Geräte wird übersprungen.
- Ist er eingeschaltet? Ausgeschaltete Jobs behalten ihren Zeitplan, laufen aber nicht.
- Ist genug Platz im Repository?

## Support kontaktieren

Schreiben Sie an [support@syslink.at](mailto:support@syslink.at) und nennen Sie:

- die Version aus **Settings > About**
- was Sie getan haben und wann (Uhrzeit)
- die genaue Meldung aus **Activity**, gern als Screenshot
- das Support-Paket aus **Logs > Download support bundle**

Schicken Sie keine Passwörter und keine Schlüssel mit.
