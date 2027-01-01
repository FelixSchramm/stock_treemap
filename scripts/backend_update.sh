#!/usr/bin/env bash
set -euo pipefail

REF="origin/main"

while [ "$#" -gt 0 ]; do
    case "$1" in
        --ref)
            if [ "$#" -lt 2 ] || [ -z "$2" ]; then
                echo "Missing value for --ref" >&2
                exit 2
            fi
            REF="$2"
            shift 2
            ;;
        --ref=*)
            REF="${1#--ref=}"
            if [ -z "$REF" ]; then
                echo "Missing value for --ref" >&2
                exit 2
            fi
            shift
            ;;
        *)
            echo "Unknown argument: $1" >&2
            exit 2
            ;;
    esac
done

BASE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/depot-backend"
RELEASES_DIR="$BASE_DIR/releases"
CURRENT_LINK="$BASE_DIR/current"
if [ -d "$BASE_DIR/repo" ]; then
    REPO_DIR="$BASE_DIR/repo"
else
    REPO_DIR="$CURRENT_LINK"
fi

PREV_TARGET="$(readlink -f "$CURRENT_LINK" 2>/dev/null || true)"
STAGE_DIR=""
TEST_TMP_DIR=""
SWITCHED=0

send_update_alert() {
    local runner="${1:-$CURRENT_LINK}"
    if [ -d "$runner" ] && command -v uv >/dev/null 2>&1; then
        (
            cd "$runner"
            uv run --frozen python -m portfolio_dashboard.backend alert update-failed
        ) >/dev/null 2>&1 || true
    fi
}

on_failure() {
    local status=$?
    trap - EXIT
    # A second signal must not cut the cleanup or the alert short.
    trap '' HUP INT TERM
    if [ "$status" -ne 0 ]; then
        if [ -n "$TEST_TMP_DIR" ]; then
            rm -rf -- "$TEST_TMP_DIR" || true
        fi
        if [ "$SWITCHED" -eq 0 ] && [ -n "$STAGE_DIR" ] && [ "$STAGE_DIR" != "$PREV_TARGET" ]; then
            rm -rf "$STAGE_DIR"
        fi
        if [ "$SWITCHED" -eq 1 ]; then
            send_update_alert "$CURRENT_LINK"
        else
            send_update_alert "${PREV_TARGET:-$CURRENT_LINK}"
        fi
    fi
    exit "$status"
}
trap on_failure EXIT

abort_tests() {
    trap '' HUP INT TERM
    # The job list knows pytest from its start on; a saved PID would be set a moment later.
    kill -TERM $(jobs -pr) 2>/dev/null || true
    wait
    exit "$1"
}

if [ ! -d "$REPO_DIR" ]; then
    echo "Repository directory not found: $REPO_DIR" >&2
    exit 1
fi

if git -C "$REPO_DIR" remote get-url origin >/dev/null 2>&1; then
    git -C "$REPO_DIR" fetch --quiet origin
fi

SHA="$(git -C "$REPO_DIR" rev-parse --verify "${REF}^{commit}")"
mkdir -p "$RELEASES_DIR"
RELEASE_DIR="$RELEASES_DIR/$SHA"

if [ "$PREV_TARGET" = "$RELEASE_DIR" ]; then
    exit 0
fi

# Build directly in the final directory because .venv shebangs embed its absolute path.
if [ -e "$RELEASE_DIR" ] && [ "$RELEASE_DIR" != "$PREV_TARGET" ]; then
    rm -rf "$RELEASE_DIR"
fi
mkdir -p "$RELEASE_DIR"
STAGE_DIR="$RELEASE_DIR"

git -C "$REPO_DIR" archive "$SHA" | tar -x -C "$RELEASE_DIR"

(
    cd "$RELEASE_DIR"
    uv sync --frozen
)

trap 'abort_tests 129' HUP
trap 'abort_tests 130' INT
trap 'abort_tests 143' TERM
# Keep the test files off /tmp (tmpfs) and outside the release being tested.
TEST_TMP_DIR="$(mktemp -d -- "$BASE_DIR/.pytest.XXXXXXXX")"
(
    cd "$RELEASE_DIR"
    # A trapped signal interrupts wait immediately so we can stop uv before cleanup.
    TMPDIR="$TEST_TMP_DIR" exec uv run --frozen pytest -q --basetemp "$TEST_TMP_DIR/pytest"
) &
wait "$!"
rm -rf -- "$TEST_TMP_DIR"
TEST_TMP_DIR=""
trap - HUP INT TERM

TMP_LINK="$BASE_DIR/.current.tmp.$$"
ln -s "$RELEASE_DIR" "$TMP_LINK"
mv -Tf "$TMP_LINK" "$CURRENT_LINK"
SWITCHED=1
STAGE_DIR=""
touch "$RELEASE_DIR"

# A failed publish must not keep the web app on the old release: the next run exits early on this commit.
PUBLISH_STATUS=0
# publish runs export_snapshot, uploads to R2, updates any mirror and backs up the DB.
if [ -n "${DEPOT_DB_PATH:-}" ] && [ -f "$DEPOT_DB_PATH" ]; then
    (
        # Linked by &&, because set -e is off in a command followed by ||.
        cd "$CURRENT_LINK" && uv run --frozen python -m portfolio_dashboard.backend publish
    ) || PUBLISH_STATUS=$?
fi

RESTART_STATUS=0
if command -v systemctl >/dev/null 2>&1; then
    load_state="$(systemctl --user show -p LoadState --value depot-web.service 2>/dev/null || true)"
    if [ "$load_state" = "loaded" ]; then
        systemctl --user restart depot-web.service || RESTART_STATUS=$?
    fi
    if systemctl --user is-active --quiet depot-mcp.service; then
        systemctl --user try-restart depot-mcp.service || {
            RESTART_STATUS=$?
            echo "Failed to restart depot-mcp.service (exit $RESTART_STATUS)" >&2
        }
    fi
fi
if [ "$RESTART_STATUS" -ne 0 ]; then
    exit "$RESTART_STATUS"
fi

while IFS= read -r old_name; do
    [ -z "$old_name" ] && continue
    [ "$old_name" = "$SHA" ] && continue
    rm -rf "$RELEASES_DIR/$old_name"
done < <(find "$RELEASES_DIR" -mindepth 1 -maxdepth 1 -type d -printf '%T@ %f\n' | sort -rn | awk 'NR > 3 {print $2}')

exit "$PUBLISH_STATUS"
