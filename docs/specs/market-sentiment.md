# Market sentiment in Märkte

Epic #129 · Integration branch `agents/market-sentiment` · Baseline main `ec21ff8`.
Build on #179, #191 and #208. The company Sentiment tab and existing breadth metrics keep their meaning.

## Outcome
Show four dated indicators under Märkte in the private Pi web app. Include German labels, source, attribution, unit, observation date, retrieval time, manual provenance and a reason for missing data. No composite score or trading signal.

## Source and fallback policy
- Fear & Greed (0–100) and VDAX-NEW (points) use optional operator-provided values only. No scraping. If an entry is missing, show “n. v.” with a reason.
- VIX (VIXCLS, points) and high-yield spread (BAMLH0A0HYM2, percent) have optional FRED CSV adapters. Default external collection off. Require operator approval of source use before enabling each series. Include source attribution. Never infer usage rights.
- Use Berlin calendar days. Values older than four days are stale. A manual source can also be stale. Prefer fresh primary, then fresh manual, then latest valid retained value with date, provenance and an outage warning. No fallback may refresh a stale observation date.
- Manual JSON is an optional local array read on the Pi. Require a known indicator ID, finite decimal value, observation date, recorded_at and safe HTTPS source. Reject future dates. Keep optional labels as supplied. No Sheet edits, credentials or real responses in the repo.

## Contract
Daily Pi collection → stored market bundle → SQLite snapshot → web API → Märkte. Preserve N-1 snapshot reads. Keep unknown fields rejected, no direct provider access from the browser, no new runtime dependencies. No Streamlit redesign, public release, service changes or extra indicators in this run.

## Acceptance
Test synthetic fresh, stale, disabled, malformed and unavailable inputs. The bundled demo must be deterministic and offline. Check 390 and 1280 px in both themes. German UI and operator docs, English tests and code. Run locked lint and tests after each step.

## Learnings
- `market_sentiment.py` does not check for future dates: a future `as_of` counts as fresh. Parsers must reject it against `fetched_at`.
- `SentimentReading.reason` accepts only keys of `REASON_TEXTS` (code -> German text), also when the codec decodes it. Add new codes there first.
- Status is never stored: call `evaluate_status(reading, now)` with an aware `now`. A stale manual entry is `stale`; its provenance stays in `retrieval`.
- Parsers live in `market_sentiment_parsers.py`: `parse_fred_csv(indicator_id, raw_bytes, fetched_at)` returns one reading; `parse_manual_sentiment(raw_bytes, fetched_at)` returns `(readings, rejected)` with `(array index, reason code)` per rejected entry. `fetched_at` must be aware.
- `parse_manual_sentiment` leaves out `vix` and `high_yield_spread` when the file does not name them; pass `readings.get(id)` to `choose_reading`. For a missing manual file pass `b"[]"`, as empty bytes mean `manual_file_unreadable`.
- Only Fear & Greed has a range check (0–100). Values of the other indicators can be negative or very large.
