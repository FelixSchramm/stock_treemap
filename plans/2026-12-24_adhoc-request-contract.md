# Plan: #153 local ad-hoc request contract and expiring result access

1. `backend/adhoc.py`: envelope (ticker, kind, session hash), atomic files under
   `DEPOT_INPUTS_DIR/adhoc/{requests,status,results}`, 24 h expiry, cleanup of own files,
   consumer calls (`pending`, `report`, `finish`) -> verify: store tests with an injected clock.
2. `request_client.py`: `AdhocRequestClient` mints and checks the session capability, reuses
   pending requests and discloses status and result to the originating session only
   -> verify: two sessions in `tests/test_request_client.py`.
3. `web/server.py`, `web/__main__.py`: submit, status and result endpoints, off unless
   `ADHOC_ENABLED=1`, `Cache-Control: no-store`, existing write guard, periodic cleanup
   -> verify: API tests with a fake consumer in `tests/test_web_requests.py`.
4. `docs/ADHOC_ANALYSIS.md`: wire format and disabled state -> verify: full tests and ruff.
