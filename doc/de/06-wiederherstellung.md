# 6. Wiederherstellung

[Zurück: Backup-Jobs](05-backup-jobs.md) · [Inhalt](README.md) · [Weiter: Betrieb](07-betrieb.md)

Testen Sie die Wiederherstellung regelmäßig. Ein Backup, das nie zurückgespielt wurde, ist nicht geprüft.

## Ganze VM

1. **Restore > Virtual machines** öffnen und die VM wählen.
2. Den Wiederherstellungspunkt wählen.
3. **Entire VM** wählen und das Ziel festlegen:
   - **New location** legt eine neue VM an. Das ist der richtige Weg für Tests, weil die ursprüngliche VM unberührt bleibt.
   - **Original location** überschreibt die vorhandene VM. Sie müssen dazu ihren Namen eintippen.
4. Bei **New location** Name, Host, Speicherort und Netzwerk wählen.
5. Die Zusammenfassung prüfen und mit **Start restore** beginnen. Den Fortschritt zeigt **Activity**.

> **Original location lässt sich nicht rückgängig machen.** Bei Proxmox VE löscht das System die alten Festplatten, bevor
> die neuen geschrieben werden. Schlägt die Wiederherstellung fehl, ist die VM ohne ihre Festplatten.

Eine VM lässt sich nur auf der Plattform wiederherstellen, von der sie stammt, also zum Beispiel Hyper-V auf Hyper-V.

Hinweise zu Hyper-V:

- Startet eine Windows-VM an einem neuen Ort, können Datenlaufwerke in der Datenträgerverwaltung offline sein. Die Daten
  sind vorhanden. In der VM als Administrator:

  ```powershell
  Get-Disk | Where-Object IsOffline | Set-Disk -IsOffline $false
  ```

- Eine neue VM bekommt ein neues, leeres TPM. Bei BitLocker brauchen Sie den Wiederherstellungsschlüssel.
- Eine VM mit Prüfpunkten lässt sich nicht am ursprünglichen Ort überschreiben. Löschen Sie die Prüfpunkte vorher oder
  wählen Sie **New location**.

## Einzelne Dateien aus einer VM

1. **Restore > Virtual machines**, VM und Wiederherstellungspunkt wählen.
2. **File-level restore** wählen und **Open restore point** anklicken.
3. Dateien und Ordner auswählen und mit **Download** als `zip` oder `tar.gz` herunterladen.

Die Dateien landen auf Ihrem Computer und nicht direkt in der VM. Mit BitLocker oder LUKS verschlüsselte Laufwerke sowie
ReFS und Storage Spaces lassen sich so nicht öffnen. Stellen Sie dann die ganze VM an einem neuen Ort wieder her.

## Dateien eines Windows-Rechners

1. **Restore > Windows Client / Server** öffnen und den Rechner wählen.
2. Beim gewünschten Backup **Browse files** anklicken.
3. Dateien auswählen und entweder mit **Download** herunterladen oder mit **Restore to machine** zurückschreiben:
   - **Into a folder** schreibt in einen Ordner, zum Beispiel `D:\Restore`. Das ist die sichere Wahl.
   - **Where they were** schreibt an den ursprünglichen Ort.
   - **Replace files that are there** ersetzt vorhandene Dateien. Ohne das Häkchen bleiben sie, wie sie sind.

Der Agent muss dafür laufen und mindestens Version 1.2.0 haben. Zurückgeschriebene Dateien erhalten die Berechtigungen des
Ordners, in dem sie landen.
