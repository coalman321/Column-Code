#!/usr/bin/env bash
# Deploy the server (backend + web app) and the firmware OTA image to the Pi.
#
# Usage: ./deploy.sh [options] [user@host]
#   user@host       SSH target (default: $DEPLOY_HOST, else pi@192.168.1.94)
#   --no-server     skip the backend / web app; only publish firmware
#   --no-firmware   skip the firmware; only deploy the backend / web app
#   --no-build      publish firmware/build/column-firmware.bin as it is,
#                   without running `idf.py build` first
#
# Environment:
#   DEPLOY_HOST     default SSH target
#   DEPLOY_DIR      checkout directory on the Pi   (default: Column-Code)
#   DEPLOY_OTA_DIR  OTA directory on the Pi        (default: column-project/ota,
#                   which docker-compose.yml mounts into the backend)
#
# Publishing firmware makes every node update itself: nodes compare their
# firmware hash with the server's on a timer (OTA_CHECK_INTERVAL_MINUTES) and
# download the new image when it differs. Use --no-firmware to hold it back.
set -euo pipefail

cd "$(dirname "$0")"

HOST="${DEPLOY_HOST:-pi@192.168.1.94}"
REMOTE_DIR="${DEPLOY_DIR:-Column-Code}"
OTA_DIR="${DEPLOY_OTA_DIR:-column-project/ota}"
DO_SERVER=1
DO_FIRMWARE=1
DO_BUILD=1

for arg in "$@"; do
    case "$arg" in
        --no-server)   DO_SERVER=0 ;;
        --no-firmware) DO_FIRMWARE=0 ;;
        --no-build)    DO_BUILD=0 ;;
        -h|--help)     sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*)            echo "Unknown option: $arg" >&2; exit 2 ;;
        *)             HOST="$arg" ;;
    esac
done

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info()  { echo -e "${GREEN}[deploy]${NC} $*"; }
warn()  { echo -e "${YELLOW}[deploy]${NC} $*"; }
error() { echo -e "${RED}[deploy]${NC} $*" >&2; exit 1; }

FW_BIN="firmware/build/column-firmware.bin"
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST")

# ── checks ───────────────────────────────────────────────────────────────────
fw_version=$(sed -n 's/^#define FIRMWARE_VERSION "\(.*\)"/\1/p' firmware/main/version.h)
be_version=$(sed -n 's/^FIRMWARE_VERSION = "\([^"]*\)".*/\1/p' backend/app/firmware.py)
[[ "$fw_version" == "$be_version" ]] || error \
    "Version mismatch: firmware/main/version.h is $fw_version but backend/app/firmware.py is $be_version"

"${SSH[@]}" true || error "Cannot reach $HOST over SSH (key-based login is required)"
info "Deploying v$fw_version to $HOST"

# ── firmware build (before touching the Pi, so a failed build deploys nothing) ─
if (( DO_FIRMWARE )); then
    if (( DO_BUILD )); then
        info "Building firmware..."
        (
            cd firmware
            if ! command -v idf.py &>/dev/null; then
                IDF_PATH="${IDF_PATH:-$HOME/esp/esp-idf}"
                [[ -f "$IDF_PATH/export.sh" ]] || error \
                    "ESP-IDF not found at $IDF_PATH — run firmware/setup_idf.sh, or use --no-build / --no-firmware"
                # shellcheck disable=SC1091
                . "$IDF_PATH/export.sh" &>/dev/null
            fi
            idf.py build >/dev/null
        ) || error "Firmware build failed — run 'idf.py build' in firmware/ to see why"
    fi
    [[ -f "$FW_BIN" ]] || error "$FW_BIN not found — build the firmware first"
    if (( ! DO_BUILD )) && [[ -n "$(find firmware/main -newer "$FW_BIN" -type f -print -quit)" ]]; then
        warn "Firmware sources are newer than $FW_BIN — publishing a stale build"
    fi
fi

# ── server ───────────────────────────────────────────────────────────────────
if (( DO_SERVER )); then
    info "Copying source to $HOST:$REMOTE_DIR ..."
    "${SSH[@]}" "mkdir -p '$REMOTE_DIR' '$OTA_DIR'"
    # No --delete, and the Pi's own data stays untouched.
    rsync -rc --itemize-changes \
        --exclude .git --exclude .claude --exclude .DS_Store \
        --exclude node_modules --exclude .svelte-kit --exclude 'build/' \
        --exclude .venv --exclude __pycache__ --exclude '*.pyc' \
        --exclude 'firmware/' --exclude 'ota/' \
        --exclude 'backend/data' --exclude 'backend/firmware' \
        --exclude 'backend/requirements.txt' \
        ./ "$HOST:$REMOTE_DIR/"

    info "Building and restarting containers (this can take a few minutes)..."
    "${SSH[@]}" "cd '$REMOTE_DIR' && docker compose up -d --build 2>&1 | tail -n 6"

    info "Waiting for the backend..."
    ok=0
    for _ in $(seq 1 30); do
        if "${SSH[@]}" "curl -fsS localhost:8000/health" &>/dev/null; then ok=1; break; fi
        sleep 2
    done
    (( ok )) || error "Backend did not come up — check: ssh $HOST 'cd $REMOTE_DIR && docker compose logs backend'"
    info "Backend is up: $("${SSH[@]}" "curl -fsS localhost:8000/firmware/version")"
fi

# ── firmware ─────────────────────────────────────────────────────────────────
if (( DO_FIRMWARE )); then
    info "Publishing firmware ($(du -h "$FW_BIN" | cut -f1 | tr -d ' ')) to $HOST:$OTA_DIR/app.bin ..."
    "${SSH[@]}" "mkdir -p '$OTA_DIR'"
    # Upload beside the target, then rename, so a node never downloads half a file.
    scp -q -o BatchMode=yes "$FW_BIN" "$HOST:$OTA_DIR/app.bin.new"
    "${SSH[@]}" "mv '$OTA_DIR/app.bin.new' '$OTA_DIR/app.bin'"

    local_sum=$(shasum -a 256 "$FW_BIN" | cut -d' ' -f1)
    remote_sum=$("${SSH[@]}" "sha256sum '$OTA_DIR/app.bin'" | cut -d' ' -f1)
    [[ "$local_sum" == "$remote_sum" ]] || error "Uploaded firmware does not match the local build"

    hash=$("${SSH[@]}" "curl -fsS localhost:8000/firmware/hash" 2>/dev/null) \
        || error "Firmware uploaded, but the backend is not serving it (is $OTA_DIR mounted?)"
    info "Backend is serving the new firmware: $hash"
    info "Nodes pick it up at their next OTA check; use the OTA button in the web app to update one now."
fi

info "Done."
