# 7. Betrieb

[Zurück: Wiederherstellung](06-wiederherstellung.md) · [Inhalt](README.md) · [Weiter: Fehlerbehebung](08-fehlerbehebung.md)

## Updates

Führen Sie als `root` denselben Befehl wie bei der Installation aus, **wenn kein Backup läuft**. Der Server startet dabei
neu und bricht laufende Backups ab.

```bash
wget -qO- https://github.com/syslink-it-systems/abr-core/releases/latest/download/install.sh | bash
```

Einstellungen, Jobs und Backups bleiben erhalten. SYS-PROTECT aktualisiert sich nicht von selbst. Debian und die Datenbank
halten Sie wie gewohnt mit `apt update && apt upgrade` aktuell.

- Das Programm auf Hyper-V-Hosts aktualisiert der Server beim nächsten Backup selbst.
- Windows-Agents aktualisieren Sie [einzeln](04-windows-agent.md#agent-installieren).

Die installierte Version steht unter **Settings > About**. Änderungen stehen im [Changelog](../../CHANGELOG.md) (Englisch).

## Den Server selbst sichern

Jobs, Zugangsdaten und Schlüssel verschlüsselter Backups liegen auf dem SYS-PROTECT-Server. Sichern Sie sie, damit Sie nach
einem Ausfall schnell weiterarbeiten können:

1. **Backup > Add configuration backup job** öffnen.
2. Mindestens ein Repository wählen, das **nicht** auf dem Server selbst liegt.
3. Ein Passwort vergeben und einen täglichen Zeitplan einstellen.

> **Bewahren Sie das Passwort außerhalb des Servers auf.** Es lässt sich nicht zurücksetzen, und ohne es ist die Sicherung
> wertlos.

Das Repository behält die aktuelle und die vorherige Sicherung.

## Den Server wiederherstellen

1. SYS-PROTECT auf einem neuen Debian 13 [installieren](01-installation.md).
2. Das Repository mit den Backups wieder hinzufügen. Meldet SYS-PROTECT, dass ein anderer Server es benutzt, bestätigen Sie
   mit **Add anyway**, sofern der alte Server wirklich außer Betrieb ist.
3. In den Details des Repositorys unter **Configuration backups** auf **Restore…** klicken und das Passwort eingeben.
4. Mit **Rebuild from repository…** im Menü des Repositorys Backups einlesen, die nach der letzten Sicherung der
   Konfiguration entstanden sind.
5. Umgebungen, Jobs und Zeitpläne prüfen und eine Wiederherstellung testen.

Ohne Sicherung der Konfiguration führt **Rebuild from repository…** die Backups trotzdem wieder in die Liste. Zugangsdaten
und Schlüssel müssen Sie dann neu eingeben, und wiederhergestellte Jobs bleiben ausgeschaltet, bis Sie sie einschalten.

Details: [ServerStateRecovery.md](../ServerStateRecovery.md) (Englisch).

## Benachrichtigungen

Unter **Settings > Notifications** meldet SYS-PROTECT zum Beispiel fehlgeschlagene Backups und knappen Speicherplatz:

- per E-Mail über Ihren SMTP-Server
- über Telegram, Slack, Discord oder ntfy

Richten Sie mindestens einen Weg ein und schicken Sie eine Testnachricht. **In-console notifications** erscheinen nur,
solange die Web-Konsole im Browser offen ist, und ersetzen das nicht.

Details: [Notifications.md](../Notifications.md) (Englisch).

## Benutzer und Rollen

Unter **Settings > Users** legen Sie für jede Person ein eigenes Konto an.

| Rolle | Darf |
| --- | --- |
| **Administrator** | Alles, auch Benutzer, Zertifikat und Benachrichtigungen |
| **Backup Administrator** | Repositories, Umgebungen und Jobs verwalten, wiederherstellen. Einzelne Backups löschen darf nur der Administrator |
| **Backup Operator** | Jobs starten und überwachen, Backups prüfen |
| **Restore Operator** | VMs und Dateien wiederherstellen |
| **Auditor** | Nur lesen, auch das Audit-Protokoll |

Eine Anmeldung mit zweitem Faktor schaltet jeder Benutzer für sich unter **Settings > Security > Two-factor sign-in** ein.
Bewahren Sie die Wiederherstellungscodes getrennt vom Telefon auf.

Wer was getan hat, steht unter **Logs > Audit log**.

## Regelmäßige Aufgaben

| Wann | Was |
| --- | --- |
| Täglich | Fehlgeschlagene Läufe unter **Activity** ansehen, falls eine Benachrichtigung kam |
| Wöchentlich | Freien Platz unter **Repositories** prüfen und ob alle Windows-Agents online sind |
| Monatlich | Eine VM an einem neuen Ort und einige Dateien wiederherstellen |
| Bei neuer Version | Server aktualisieren, danach Agents |

## Kommandozeile

Auf dem Server steht der Befehl `abr` bereit, zum Beispiel für Skripte:

```bash
abr auth login --name admin
abr system health
abr job list
```

Alle Befehle: [AltaStorCLI.md](../AltaStorCLI.md) (Englisch).
