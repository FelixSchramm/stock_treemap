# ADR 0013: Analysen nach Technik, Fundamental und Sentiment; Märkte ersetzt Indizes

- **Datum:** 2026-12-18
- **Status:** Angenommen; Umsetzung geplant in Epic #179 (#180–#190) zusammen mit #148 (#149–#152, #154)
- **Herkunft:** Besitzerentscheidungen vom 18.12.2026 (Gliederung, Tab-Namen, Indikatorgruppen, Indizes, SEC-Meldungen); Zuordnung der einzelnen Themen und Rechenregeln technisch.
- **Ergänzt:** [0008](0008-treemap-und-bedienung.md) (Bedienung), [0010](0010-innerer-wert-fcff.md) (Ort des Inneren Werts in der Navigation)

## Kontext

Der Tab „Analyse“ bündelt 29 Themen in Gruppen, die weder der Fachsprache noch der Arbeitsweise des Besitzers folgen: Kursrisiko, Geschäftsmodell und Analystenerwartungen stehen nebeneinander, der Innere Wert ist ein eigener Tab. Technische Indikatoren sind kaum vertreten. „Märkte“ zeigt bereits Weltindizes, Sektoren und die Indexmitglieder; „Indizes“ wiederholt das mit einer zweiten Datenquelle (Index-Blätter im Sheet).

## Entscheidung

**Drei Analyse-Tabs statt „Analyse“ und „Innerer Wert“**, mit kurzen Namen und einer gemeinsamen Unternehmensauswahl (Auswahl, Währung, Rendite und Zeitfenster bleiben beim Tabwechsel erhalten). Den Unterbereich „Überblick“ gibt es nicht mehr.

| Tab | Unterbereiche |
| --- | --- |
| Technik | Signale, Trend & Marken (mit Unterstützungen und Widerständen), Momentum, Volatilität, Volumen, Rendite & Risiko |
| Fundamental | Geschäft, Kapital & Bilanz, Bewertung, Meldungen (SEC), Innerer Wert (zuletzt) |
| Sentiment | Analysten, Ergebnisse & Erwartungen, Eigentümer & Insider, Optionen |

**Technik wird erweitert** um alle vier Indikatorgruppen: Signal-Karte und Widerstände (Swing-Hochs, Zonen), MACD und relative Stärke gegen den Vergleichsindex, Bollinger-Bänder (Standardabweichung ddof=0) und ATR nach Wilder mit Stop bei 2×ATR, sowie Volumen (relatives Volumen, OBV, Volumenprofil über 252 Handelstage mit 24 Klassen, Point of Control und 70-%-Value-Area). Rechenregeln und Beispiele stehen in den Issues #184–#189; Erklärungen im Handbuch Kapitel 4.

**Innerer Wert** bleibt fachlich nach [0010](0010-innerer-wert-fcff.md) und wird letzter Unterbereich von Fundamental.

**SEC-Daten** (EDGAR, Epic #148) werden unter Fundamental eingeordnet; Meldungen (8-K, verspätete und geänderte Berichte) als Unterbereich „Meldungen“ vor dem Inneren Wert.

**Indizes entfällt.** Märkte übernimmt den Indexstand mit Jahreskurve und eine Indexauswahl; Mitglieder kommen weiter aus der festen Liste `index_members.csv`. Der Sheet-Index-Lader wird entfernt. Die Index-Blätter im Sheet des Besitzers bleiben unberührt; ob er sie löscht, entscheidet er selbst.

**Zurückgestellt:** Ad-hoc-Ticker, Vergleichsfeld und LLM-Einschätzung (#153, #155, #156) folgen in einem späteren Epic zur LLM-Analyse.

## Alternativen

- Vierte Kategorie „Überblick“: wiederholt nur Werte der anderen Tabs.
- Innerer Wert als eigener Tab: trennt die Bewertung von den Fundamentaldaten, auf denen sie beruht.
- Indizes behalten: zwei Datenquellen für dieselben Indizes, die auseinanderlaufen können.

## Konsequenzen

Alte Lesezeichen auf „Analyse“, „Unternehmensanalyse“ und „Innerer Wert“ werden auf den passenden neuen Tab umgeleitet. Neue Indikatoren brauchen keine neuen Netzabrufe, weil die Kurshistorie mit OHLCV bereits geladen wird. Mit [0014](0014-pi-backend-und-r2.md) werden alle Themen später auf dem Pi vorberechnet; die Gliederung bleibt dabei gleich.

## Referenzen

- Epic #179, Spec `docs/specs/analysis-tabs.md`; Epic #148, Spec `docs/specs/adhoc-analysis.md` (Branch `agents/analysis-tabs`)
- [Handbuch](../../handbook.md) Kapitel 4–6
