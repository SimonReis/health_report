# Health Report – Einrichtung (ca. 15 Minuten, einmalig)

Dieses Projekt liest jede Nacht um 3 Uhr deine Notion-Datenbanken (Gym-Log OK, Gym-Log UK, Gewicht, Trainingsplan)
und baut daraus eine Seite mit Diagrammen. Die Seite bettest du einmal in Notion ein, danach aktualisiert sie sich von selbst.

Dateien in diesem Ordner:

| Datei | Wofür |
|---|---|
| `build_report.py` | liest Notion und baut die Diagramme |
| `requirements.txt` | Python-Pakete |
| `.github/workflows/health-report.yml` | Zeitplan: jeden Tag um 3 Uhr |

---

## 1. Notion: Zugang für das Skript anlegen

1. Öffne https://www.notion.so/profile/integrations und klicke **Neue Integration**.
2. Name: `Health Report`, Typ: **Intern**, Workspace: deiner.
3. Unter **Funktionen** reicht **Inhalte lesen**. Alles andere ausschalten.
4. Speichern und den **Internal Integration Secret** kopieren (beginnt mit `ntn_`). Den brauchst du in Schritt 3.
   Bitte die automatische Token-Rotation **nicht** einschalten, sonst bricht der nächtliche Lauf ab.
5. Öffne in Notion die Seite **Health Dashboard** → oben rechts **•••** → **Verbindungen** → **Health Report** hinzufügen.
   Damit darf das Skript alle Datenbanken darunter lesen (auch das Gewicht im Health Report).

## 2. GitHub: Projekt anlegen

1. Kostenloses Konto auf https://github.com anlegen (falls noch nicht vorhanden).
2. Oben rechts **+** → **New repository**. Name: `health-report`, Sichtbarkeit: **Public**
   (GitHub Pages ist nur für öffentliche Projekte kostenlos; dein Notion-Schlüssel bleibt trotzdem geheim, siehe Schritt 3).
3. Im neuen Projekt **Add file → Upload files** und `build_report.py`, `requirements.txt` und `README.md` hochladen → **Commit changes**.
4. Die Zeitplan-Datei liegt in einem versteckten Ordner, den man am Mac nicht per Drag & Drop sieht. Darum so:
   **Add file → Create new file**, als Dateiname genau `.github/workflows/health-report.yml` eintippen
   und den Inhalt der Datei `health-report.yml` aus diesem Paket hineinkopieren → **Commit changes**.

## 3. Zwei Geheimnisse hinterlegen

Im Projekt: **Settings → Secrets and variables → Actions → New repository secret**, zweimal:

| Name | Secret |
|---|---|
| `NOTION_TOKEN` | der kopierte `ntn_…`-Schlüssel aus Schritt 1 |
| `REPORT_PATH` | deine geheime Adresse (Zufallswort aus a-z und 0-9, mind. 12 Zeichen) |

GitHub zeigt beides danach niemandem mehr an, auch nicht in öffentlichen Projekten.
Weil die geheime Adresse nur als Secret existiert, steht sie nirgends im öffentlichen Code.

## 4. Veröffentlichung einschalten

**Settings → Pages → Build and deployment → Source: GitHub Actions**

## 5. Erster Lauf

**Actions → Health Report → Run workflow**. Nach 1–2 Minuten ist alles grün.
Deine Seite: `https://DEIN-GITHUB-NAME.github.io/health-report/DEINE-GEHEIME-ADRESSE/`
(die Adresse ohne den geheimen Teil zeigt bewusst nur eine leere Seite)

## 6. In Notion einbetten

In der Notion-Seite **Health Report** `/embed` tippen, die Adresse einfügen und den Rahmen groß genug ziehen.

---

## Gut zu wissen

- **Neue Daten** erscheinen am nächsten Morgen. Willst du sofort aktualisieren: **Actions → Health Report → Run workflow**.
- **Gewichte im Gym-Log** wie gewohnt pro Satz eintragen: `50-60-60`, Kommazahlen mit Komma, Klammern sind ok: `5-(7,5)-5`.
  Neue Übungs-Spalten werden automatisch mitgezählt. Ausgenommen sind Spalten mit „Notiz“, „Plank“, „Hüftbeuger“ oder „Sixpack“ im Namen.
- **Dauer** in Stunden in der Spalte `Dauer` (z. B. `1` oder `1,25`).
- **Läufe** zählen im Gesamttraining, wenn sie im Trainingsplan als **Erledigt** abgehakt sind.
- **Datenbank umbenennen** ist egal. Wenn du aber `Datum`, `Dauer`, `Gewicht (kg)`, `Typ`, `Erledigt` oder `Dauer (min)` umbenennst,
  muss das Skript angepasst werden.
- **Sichtbarkeit:** Die Diagramme liegen unter der geheimen Adresse, Suchmaschinen sind ausgesperrt. Wer den vollständigen Link kennt, sieht sie, also nicht weitergeben.
  Ist der Link doch mal rausgegangen: `REPORT_PATH` in den Secrets ändern und **Run workflow** starten, dann gilt sofort die neue Adresse und die alte ist weg.
- **Zeitplan:** GitHub schaltet Zeitpläne in Projekten ohne Aktivität nach 60 Tagen ab. Das Skript macht deshalb am 1. jedes Monats
  einen kleinen automatischen Eintrag (`.keepalive`), damit das nicht passiert.
- **Fehler:** Schlägt ein Lauf fehl, schickt GitHub dir eine E-Mail. Häufigste Ursache: Die Seite ist in Notion nicht mehr mit der Integration verbunden.

Test ohne Notion: `pip install -r requirements.txt && python build_report.py --sample testdaten.json --out test/index.html`
