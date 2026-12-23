# DCF-Investitionsphase und Reverse DCF bei negativem Basis-Cashflow (#152)

1. `ScenarioAssumptions.investment_phase_reason` ergänzen. In `dcf._numbers` ersetzt die Modellgrenze `investment_phase_negative_history` den Sperrgrund `historical_fcff_not_positive`, wenn ein Grund gesetzt und EBIT in jedem Historienjahr positiv ist. Die Sensitivität folgt derselben Regel. Tests mit EBIT 20/22/25 und FCFF −5/−10/−30 (AC1, AC2).
2. Codec: Schlüssel nur bei gesetztem Grund schreiben, ältere Payloads ohne Schlüssel als `None` lesen (AC3).
3. Detailansicht: Kontrollkästchen „Investitionsphase“ mit Pflichtgrund, Grund beim Ergebnis, Text der Modellgrenze (AC6).
4. `implied_target_fcf` mit linearem Anlauf bis Jahr 3 und `brentq` auf [0, Börsenwert]. Thema 27 nutzt die Funktion bei FCF ≤ 0 und nennt die Parameter (AC4, AC5).
5. DCF_CALCULATION, VALUATION_DETAIL und EXPLORATION aktualisieren. Mit `uv run --locked ruff check .` und `uv run --locked pytest` abschließen.
