# 3. Umgebungen verbinden

[Zurück: Repositories](02-repositories.md) · [Inhalt](README.md) · [Weiter: Windows-Rechner](04-windows-agent.md)

Unter **Inventory > Add environment** verbinden Sie die Plattform, deren VMs gesichert werden sollen. Danach erscheinen
die VMs in der Liste. **Rescan** liest später hinzugekommene VMs ein.

![Auswahl der Plattform unter Add environment](bilder/plattform-auswahl.png)

- [Microsoft Hyper-V](#microsoft-hyper-v)
- [VMware vCenter und ESXi](#vmware-vcenter-und-esxi)
- [Proxmox VE](#proxmox-ve)
- **Windows Client / Server** wird nicht verbunden, sondern meldet sich über den [Agent](04-windows-agent.md) selbst an.

## Microsoft Hyper-V

Auf dem Hyper-V-Host installieren Sie nichts. Der Server meldet sich über WinRM an und bringt sein Backup-Programm mit.

**1. WinRM über HTTPS einschalten.** Auf jedem Host, bei einem Cluster auf jedem Knoten, in der PowerShell als
Administrator:

```powershell
$cert = New-SelfSignedCertificate -DnsName $env:COMPUTERNAME -CertStoreLocation Cert:\LocalMachine\My
New-Item -Path WSMan:\localhost\Listener -Transport HTTPS -Address * -CertificateThumbPrint $cert.Thumbprint -Force
New-NetFirewallRule -DisplayName 'WinRM HTTPS' -Direction Inbound -Protocol TCP -LocalPort 5986 -Action Allow
```

**2. Host hinzufügen.** **Add environment > Microsoft Hyper-V**, dann Adresse, Benutzer und Passwort eingeben. Das Konto
muss auf jedem Knoten lokaler Administrator sein. Schalten Sie für das Zertifikat aus Schritt 1 **Skip TLS verification**
ein. Bei einem Cluster genügt ein Knoten oder der Name des Clusters.

**3. Repository wählen.** Hyper-V-Backups brauchen ein SMB- oder S3-Repository oder ein lokales, das der Server freigibt.
Jeder Host muss es selbst erreichen.

Gut zu wissen:

- Incremental-Backups brauchen VMs mit Konfigurationsversion 8.0 oder neuer. Ältere VMs werden jedes Mal vollständig
  gesichert.
- Direkt durchgereichte Festplatten und gemeinsam genutzte VHD-Sets (`.vhds`) werden übersprungen. Das Backup meldet das
  als Warnung.
- Auf dem Laufwerk der VM muss Platz frei sein, weil während des Backups ein Prüfpunkt besteht. Unter 1 GB bricht das
  Backup ab, bevor es die VM anfasst.

Details: [HyperVBackup.md](../HyperVBackup.md) (Englisch).

## VMware vCenter und ESXi

- **VMware vCenter:** für alle ESXi-Hosts, die ein vCenter verwaltet.
- **VMware ESXi (standalone):** für einen einzelnen Host ohne vCenter, mit seiner eigenen Adresse und dem `root`-Konto.
- **VMware Standalone - SSH:** für einen einzelnen Host mit der kostenlosen ESXi-Lizenz, siehe unten.

Schalten Sie **Skip TLS verification** ein, wenn der Host sein ursprüngliches, selbst ausgestelltes Zertifikat verwendet.

> **Kostenlose ESXi-Lizenz: Host als „VMware Standalone - SSH“ hinzufügen.** Diese Lizenz erlaubt über die
> VMware-Schnittstelle nur Lesezugriff. Als „VMware ESXi (standalone)“ lässt sich der Host zwar hinzufügen, ein Backup
> schlägt aber fehl, zum Beispiel mit `RestrictedVersion`. Die Lizenz steht im ESXi Host Client unter
> **Verwalten > Lizenzierung**; die kostenlose heißt „vSphere 8 Hypervisor“ (bei Version 7 entsprechend).

### VMware Standalone - SSH

SYS-PROTECT legt Snapshots und wiederhergestellte VMs auf diesem Host über SSH an.

- Starten Sie im ESXi Host Client unter **Verwalten > Dienste** den Dienst **TSM-SSH** und lassen Sie ihn mit dem Host
  starten. Der Server muss den SSH-Port (22) des Hosts erreichen.
- Ist der Host schon als „VMware ESXi (standalone)“ eingetragen, entfernen Sie diesen Eintrag zuerst. Eine Adresse kann
  nur einmal eingetragen sein.
- Inkrementelle Backups gibt es erst, nachdem eine VM einmal ausgeschaltet und ohne Snapshots gesichert wurde. Bis dahin
  liest jedes Backup die ganzen Festplatten.
- Eine Wiederherstellung legt immer eine neue VM an. Eine vorhandene VM zu ersetzen und Replikation auf diesen Host sind
  nicht möglich.

Zum Lesen der VMware-Festplatten ist LibreVDDK bereits enthalten. Sie müssen nichts von VMware herunterladen. Die Auswahl
steht unter **Settings > VMware**.

## Proxmox VE

Unterstützt wird Proxmox VE 9. Gesichert werden VMs, keine Container.

> **Zusätzlicher Schritt nötig.** Das Installationspaket von SYS-PROTECT enthält das Paket `abr-pve-backup` für die
> Proxmox-Knoten derzeit nicht. Ohne dieses Paket wird die Einrichtung abgelehnt. Es muss vorher auf jedem Knoten
> installiert sein. Wenden Sie sich dafür an [support@syslink.at](mailto:support@syslink.at).

Danach: **Add environment > Proxmox VE** mit der Adresse eines Knotens, Port 8006, `root@pam` und dem Passwort. SYS-PROTECT
nutzt das Passwort einmal zur Einrichtung und speichert es nicht. Es legt dabei einen eigenen SSH-Schlüssel, den Benutzer
`abr@pve` und einen Backup-Speicher an.

Der Server und alle Knoten müssen Port 8006 und 22 beziehungsweise das Repository erreichen und die gleiche Uhrzeit haben
(NTP). Ein S3-Repository braucht eigene Zugangsschlüssel.

Backups starten Sie immer aus SYS-PROTECT. Aus der Proxmox-Oberfläche gestartete Backups auf diesen Speicher werden
abgelehnt.

Details: [ProxmoxBackup.md](../ProxmoxBackup.md) (Englisch).
