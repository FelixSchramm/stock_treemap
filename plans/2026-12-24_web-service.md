# Plan: #241 depot-web.service, restart hook and WEB_APP.md

1. `deploy/systemd/depot-web.service` (user unit, port 8505, `MemoryMax=300M`, `RestartSec`
   so the bind is retried until Tailscale is up) -> verify: unit test and `systemd-analyze verify`.
2. `scripts/install_backend.sh --web`: install and enable the web unit only with the flag, because
   `backend_update.sh` restarts (and thereby starts) any loaded `depot-web.service`
   -> verify: script tests with a temp `HOME` and a fake `systemctl`.
3. Restart hook: unit name already matches; the update tests get a fake `systemctl` so they never
   restart the real service on the Pi -> verify: test for the restart call.
4. `docs/WEB_APP.md`, links from `README.md`, `docs/DEVELOPMENT.md`, `docs/PI_BACKEND.md`
   -> verify: full test suite (also with the new env variables set, as during a Pi update) and ruff.
