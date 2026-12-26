# ADR 0016: Marktstimmung unter Märkte mit ausdrücklich freigegebenen Quellen

- **Datum:** 2026-12-25
- **Status:** Vorgeschlagen; Umsetzung Epic #129 (#343–#347), Stressindex #412
- **Herkunft:** Epic #129 und [Epic-Spezifikation](../specs/market-sentiment.md); Datentypen und Auswahlregeln technisch
- **Ergänzt:** [0014](0014-pi-backend-und-r2.md) (Snapshot als Schnittstelle), [0015](0015-web-app.md) (Web-App liest nur den Snapshot)

## Kontext

Vier marktweite Kennzahlen sollen den Bereich **Märkte** ergänzen: Fear & Greed Index, VIX,
VDAX-NEW und High-Yield-Spread. Weil ohne Zustimmung der Anbieter keine davon abgerufen wird,
kommt mit #412 der Stressindex CISS der EZB (Euroraum und USA) dazu. Sie stammen von verschiedenen Anbietern mit eigenen
Nutzungsbedingungen. Die Unternehmens-Analyse hat bereits einen Bereich `Sentiment`
([ADR 0013](0013-analyse-tabs.md)); er beschreibt einzelne Aktien.

## Entscheidung

- **Ort.** Die Kennzahlen stehen unter **Märkte**, nicht im Unternehmens-Tab `Sentiment`. Dessen
  Bedeutung und die vorhandene Marktbreite bleiben unverändert.
- **Quellen.** Rechte zum Scraping oder zur kommerziellen Nutzung werden nicht angenommen. Fear &
  Greed und VDAX-NEW kommen nur aus optionalen, vom Betreiber erfassten Werten. VIX und
  High-Yield-Spread haben optionale FRED-CSV-Adapter, die ausgeschaltet sind, bis der Betreiber
  die Nutzung je Reihe freigibt. Jede Anzeige nennt ihre Quelle.
- **Stressindex (2026-12-26).** Die Nutzungsbedingungen von FRED und Cboe erlauben das Speichern
  nicht ohne Zustimmung; VIX und High-Yield-Spread bleiben deshalb ohne manuellen Wert „n. v.“.
  Die Anspannung zeigt stattdessen der New CISS der EZB: öffentliche ESZB-Statistik, frei nutzbar
  mit Quellenangabe und ohne Änderung der Daten. Sein Abruf ist ohne Einstellung eingeschaltet,
  der Betreiber hat die Quelle freigegeben. Eine Kennzahl setzt ihre eigene Frist bis „veraltet“,
  beim CISS 14 statt 4 Tage.
- **Datenpfad.** Täglicher Lauf auf dem Pi, Marktstand, SQLite-Snapshot, Web-API, Märkte. Der
  Browser ruft keinen Anbieter direkt auf.
- **Fachmodell.** `market_sentiment.py` ist frei von Oberfläche und Netz, rechnet mit `Decimal`
  und führt fehlende Werte als `None` mit Grund. Der Status wird bei jedem Aufruf aus dem
  Beobachtungsdatum berechnet, nicht gespeichert.
- **Keine Empfehlung.** Kein Gesamtwert, kein Kauf- oder Verkaufssignal, keine selbst vergebenen
  Stimmungsstufen.

Regeln, Einheiten und Schwellen stehen in [MARKET_SENTIMENT.md](../MARKET_SENTIMENT.md).

## Alternativen

- Webseiten der Anbieter auslesen (Scraping): ohne belegte Nutzungsrechte und bruchanfällig.
- Nur manuelle Werte für alle vier: unnötiger Pflegeaufwand für Reihen mit offizieller CSV-Datei.
- Gemeinsamer Stimmungswert aus allen vier: verdeckt Alter und Herkunft und wirkt wie ein Signal.
- Einordnung in den Tab `Sentiment`: vermischt Marktlage und Einzelunternehmen.

## Konsequenzen

Ohne Freigabe und manuelle Werte zeigen die vier ersten Kennzahlen „n. v.“ mit Grund; der
Stressindex braucht beides nicht. Der Betreiber
pflegt manuelle Werte selbst; veraltete Werte bleiben mit Datum und Hinweis sichtbar. Neue
Laufzeit-Abhängigkeiten sind nicht nötig. Streamlit wird nicht umgestaltet.
