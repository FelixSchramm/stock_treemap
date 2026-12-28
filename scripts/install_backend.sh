#!/usr/bin/env bash
set -euo pipefail

WEB=0
ADHOC=0
for arg in "$@"; do
    case "$arg" in
        --web) WEB=1 ;;
        --adhoc) ADHOC=1 ;;
        *)
            echo "Unknown argument: $arg" >&2
            exit 2
            ;;
    esac
done

ENV_FILE="${HOME}/.config/depot-backend.env"
UNIT_SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/deploy/systemd"
UNIT_DST="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

if [ ! -f "$ENV_FILE" ] || [ -L "$ENV_FILE" ]; then
    echo "Environment file missing or not a regular file: $ENV_FILE" >&2
    exit 1
fi

MODE="$(stat -c '%a' "$ENV_FILE")"
if [ "$MODE" != "600" ]; then
    echo "Environment file must have mode 0600 (found $MODE): $ENV_FILE" >&2
    exit 1
fi

if [ ! -d "$UNIT_SRC" ]; then
    echo "Systemd unit directory not found: $UNIT_SRC" >&2
    exit 1
fi

mkdir -p "$UNIT_DST"
for unit in "$UNIT_SRC"/*.service "$UNIT_SRC"/*.timer "$UNIT_SRC"/*.path; do
    name="$(basename "$unit")"
    # backend_update.sh restarts, and thereby starts, an installed web unit: only on request.
    if [ "$name" = "depot-web.service" ] && [ "$WEB" -eq 0 ]; then
        continue
    fi
    if [[ "$name" = depot-adhoc.* ]] && [ "$ADHOC" -eq 0 ]; then
        continue
    fi
    install -m 0644 "$unit" "$UNIT_DST/$name"
done

systemctl --user daemon-reload
systemctl --user enable --now depot-daily.timer depot-live.timer depot-poll.timer depot-poll.path
if [ "$WEB" -eq 1 ]; then
    systemctl --user enable --now depot-web.service
fi
if [ "$ADHOC" -eq 1 ]; then
    systemctl --user enable --now depot-adhoc.timer depot-adhoc.path
fi
