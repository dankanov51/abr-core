# 2. Repositories

[Zurück: Installation](01-installation.md) · [Inhalt](README.md) · [Weiter: Umgebungen verbinden](03-umgebungen.md)

Ein Repository ist der Ort, an dem Backups liegen. Ohne Repository lässt sich kein Backup-Job anlegen.

| Typ | Geeignet für | Hinweis |
| --- | --- | --- |
| **SMB / CIFS share** | NAS oder Dateiserver | Empfohlen, wenn ein NAS vorhanden ist |
| **S3 storage** | AWS S3 und kompatible Speicher | Backups lassen sich gegen Löschen sperren (Object Lock) |
| **Local storage** | Ordner auf dem SYS-PROTECT-Server | Der Server gibt den Ordner automatisch für Hyper-V und Proxmox VE frei |

Nach der Installation gibt es bereits das lokale „Initial Repo“ auf dem Server selbst.

## NAS als SMB-Freigabe hinzufügen

Auf dem NAS brauchen Sie eine Freigabe und ein Konto mit Schreibrechten. Auf dem Linux-Server müssen Sie nichts einbinden,
das erledigt SYS-PROTECT, auch nach einem Neustart.

1. **Repositories > Add repository** öffnen und als **Type** **SMB / CIFS share** wählen.
2. Unter **Share path (UNC)** die Freigabe eintragen, zum Beispiel `\\nas01\backup`.
3. **Repository account** und **Password** ausfüllen.
4. Auf **Test connection** klicken.
5. Mit **Add repository** speichern.

<img src="bilder/smb-repository.png" alt="Formular Add repository für eine SMB-Freigabe, mit der Option SMB2" width="420">

**Already mounted on this appliance** bleibt ausgeschaltet. Die Option ist nur für Freigaben gedacht, die Sie selbst zum
Beispiel in `/etc/fstab` eingebunden haben.

### SMB3 und SMB2

SYS-PROTECT verbindet sich mit **SMB 3 und Verschlüsselung**. Ein NAS muss also SMB 3 mit Verschlüsselung anbieten, was
sich bei vielen Geräten erst in den SMB-Einstellungen einschalten lässt.

Nur für alte Geräte ohne SMB 3 gibt es das Häkchen **SMB2**:

- SMB 2 ist **nicht verschlüsselt**. Die Backups sind im Netzwerk mitlesbar. Verwenden Sie es nur in einem
  vertrauenswürdigen internen Netz.
- SYS-PROTECT wechselt nie von selbst auf SMB 2.
- Geräte, die nur SMB 2.0 können, eignen sich nicht für Proxmox-Backups. SMB 2.1 ist dafür vorgesehen.
- SMB 1 wird nicht unterstützt.

Das Häkchen lässt sich später über **Edit settings** im Menü des Repositorys ändern.

### Backups gegen den Host sperren

Optional können Sie unter **Host account** ein zweites Konto angeben. Hyper-V-Hosts und Proxmox-Knoten bekommen dann nur
dieses Konto, und SYS-PROTECT nimmt ihm nach jedem Backup die Schreibrechte auf das fertige Backup. Ein kompromittierter
Host kann ältere Backups so nicht löschen oder verschlüsseln. Wie die Freigabe dafür vorbereitet wird, steht in
[LockedSessions.md](../LockedSessions.md) (Englisch).

## S3-Speicher hinzufügen

Wählen Sie **S3 storage** und geben Sie **Bucket**, **Region**, **Access key ID** und **Secret access key** an.
**Endpoint** ist nur bei S3-kompatiblen Anbietern nötig und bleibt bei AWS leer.

Mit **Immutable backups (Object Lock)** kann ein Backup bis zum Ablauf der Frist nicht gelöscht oder überschrieben werden:

- **Governance:** Ein Konto mit besonderer Berechtigung kann die Sperre vorzeitig aufheben.
- **Compliance:** Niemand kann die Sperre verkürzen. Der Speicherplatz wird bis zum Ablauf bezahlt.

## Pflege

Im Menü eines Repositorys:

- **Verify repository** prüft, ob das Repository erreichbar und beschreibbar ist.
- **Rescan** gleicht die bekannten Backups mit den vorhandenen Dateien ab.
- **Set as default** schlägt das Repository in neuen Backup-Jobs vor.
- **Rebuild from repository…** liest vorhandene Backups wieder ein, zum Beispiel nach dem Verlust des Servers. Siehe
  [Betrieb](07-betrieb.md#den-server-wiederherstellen).
