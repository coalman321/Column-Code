#!/usr/bin/env bash
# Flash the firmware onto several ESP32-C6 boards, one at a time.
# Usage: ./flash_all.sh [count] [port]
#   count  number of boards to flash (default 6)
#   port   serial port; auto-detected (/dev/cu.usbmodem*) if omitted
set -euo pipefail

cd "$(dirname "$0")"
COUNT="${1:-6}"
PORT_ARG="${2:-}"

if ! command -v idf.py &>/dev/null; then
    IDF_PATH="${IDF_PATH:-$HOME/esp/esp-idf}"
    # shellcheck disable=SC1091
    . "$IDF_PATH/export.sh" >/dev/null
fi

echo "Building..."
idf.py build

for ((i = 1; i <= COUNT; i++)); do
    echo ""
    read -r -p "Plug in board $i of $COUNT (unplug the previous one), then press Enter..." _
    PORT="$PORT_ARG"
    if [[ -z "$PORT" ]]; then
        # shellcheck disable=SC2012
        PORT="$(ls /dev/cu.usbmodem* /dev/cu.usbserial* /dev/ttyACM* /dev/ttyUSB* 2>/dev/null | head -n1 || true)"
    fi
    if [[ -z "$PORT" ]]; then
        echo "No serial port found. Hold BOOT, tap RESET, and retry." >&2
        ((i--)); continue
    fi
    echo "Flashing board $i on $PORT..."
    if idf.py -p "$PORT" flash; then
        echo "Board $i done. MAC: $(python3 -m esptool --port "$PORT" read_mac 2>/dev/null | grep -m1 '^MAC' || echo unknown)"
    else
        echo "Flash failed for board $i; retrying this board." >&2
        ((i--))
    fi
done

echo ""
echo "All $COUNT boards flashed."
