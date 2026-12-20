#!/usr/bin/env bash
set -euo pipefail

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
for unit in "$UNIT_SRC"/*.service "$UNIT_SRC"/*.timer; do
    install -m 0644 "$unit" "$UNIT_DST/$(basename "$unit")"
done

systemctl --user daemon-reload
systemctl --user enable --now depot-daily.timer depot-live.timer depot-poll.timer
