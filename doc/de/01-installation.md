# 1. Installation

[Inhalt](README.md) · [Weiter: Repositories](02-repositories.md)

## Voraussetzungen

- **Debian 13** (64 Bit, amd64), frisch installiert und nur für SYS-PROTECT, als VM oder eigener Server.
- Zum Start **4 GB RAM** und **2 Prozessorkerne**.
- **5 GB frei** auf `/var`, dazu Platz für Backups, die auf dem Server selbst liegen sollen.
- Eine **feste IP-Adresse**, am besten mit einem DNS-Namen. Windows-Agents suchen den Server unter der Adresse, mit der
  sie installiert wurden, siehe [Adresse des Servers](04-windows-agent.md#wenn-sich-die-adresse-des-servers-ändert).
- Die Ports **443** und **80** dürfen nicht belegt sein.
- Internetzugang über HTTPS zu `github.com`, `deb.debian.org`, `repo.mongodb.org` und `pgp.mongodb.com`.
- Ein Prozessor mit **AVX**, den die Datenbank braucht.

**Server als Hyper-V-VM:** Der Kompatibilitätsmodus des Prozessors muss aus sein, sonst fehlt AVX. Bei ausgeschalteter VM
in der PowerShell des Hosts:

```powershell
Set-VMProcessor <VM-Name> -CompatibilityForMigrationEnabled $false
```

**Debian von der DVD:** Das funktioniert. Das Installationsskript schaltet die DVD als Paketquelle ab und trägt die
Debian-Server ein, wenn kein Spiegelserver eingerichtet ist.

> **Backups gehören auf andere Hardware als die Maschinen, die sie schützen.** Läuft SYS-PROTECT als VM auf dem Host, den
> es sichert, legen Sie das Repository auf ein NAS oder ein anderes Gerät. Sonst gehen bei einem Defekt des Hosts auch die
> Backups verloren.

## Installieren

Als `root` auf dem Debian-Server:

```bash
wget -qO- https://github.com/syslink-it-systems/abr-core/releases/latest/download/install.sh | bash
```

Das dauert einige Minuten. Am Ende zeigt das Skript die Adresse der Web-Konsole, den Benutzer (`admin`) und ein Passwort,
das nur für diese Installation erzeugt wurde.

## Erste Anmeldung

1. Öffnen Sie die angezeigte Adresse im Browser. Der Browser warnt vor dem Zertifikat, weil der Server es selbst erstellt
   hat. Bestätigen Sie die Ausnahme.
2. Melden Sie sich an.
3. Ändern Sie das Passwort unter **Settings > Security > Access & policy**.

Ein eigenes Zertifikat lässt sich unter **Settings > Security > HTTPS certificate** mit **Replace certificate**
einspielen. Windows-Agents ab Version 1.4.0 übernehmen es von selbst. Ältere
[aktualisieren](04-windows-agent.md#wenn-sich-das-zertifikat-des-servers-ändert) Sie vorher.

## Netzwerk

| Von | Nach | Port | Wofür |
| --- | --- | --- | --- |
| Administrator | SYS-PROTECT-Server | 443 | Web-Konsole |
| SYS-PROTECT-Server | Hyper-V-Host (jeder Knoten) | 5986 | WinRM über HTTPS |
| Hyper-V-Host (jeder Knoten) | NAS, oder Server bei lokalem Repository | 445 | Backups schreiben |
| SYS-PROTECT-Server | vCenter, ESXi-Hosts | 443, 902 | VMware |
| SYS-PROTECT-Server | ESXi-Host als „VMware Standalone - SSH“ | zusätzlich 22 | SSH |
| SYS-PROTECT-Server | Proxmox-Knoten | 8006, 22 | API und SSH |
| Proxmox-Knoten | NAS, oder Server bei lokalem Repository | 445 | Backups schreiben |
| SYS-PROTECT-Server | NAS | 445 | Repository einbinden |
| Windows-Rechner mit Agent | SYS-PROTECT-Server | 443 | Backup und Wiederherstellung |

Bei einem S3-Repository tritt an die Stelle von Port 445 die HTTPS-Adresse des S3-Speichers.

## Wo was liegt

Ordner, Dienste und Pakete tragen weiterhin den Namen der ursprünglichen Software.

| | |
| --- | --- |
| Einstellungen | `/etc/altastor-backup/server.conf` |
| Daten, Schlüssel und das Repository „Initial Repo“ | `/var/lib/altastor-backup` |
| Protokolle | `/var/log/altastor-backup` und `journalctl -u altastor-backup-server` |
| Dienst | `systemctl status altastor-backup-server` |

Nach einer Änderung an `server.conf` starten Sie den Dienst neu: `systemctl restart altastor-backup-server`.

## Entfernen

```bash
apt remove altastor-backup-server
```

Einstellungen, Daten und Backups bleiben dabei erhalten.
