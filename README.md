# Column-Code

Monorepo containing the web app, backend API, and ESP32-C6 firmware.

## Repository Structure

```
column-project/
├── web_app/      # Svelte 5 / SvelteKit frontend
├── backend/      # Python FastAPI backend
└── firmware/     # ESP32-C6 firmware (ESP-IDF)
```

---

## Web App

**Requirements:** Node.js 18+

```bash
cd web_app
npm install
```

### Development

```bash
npm run dev
```

### Production Build

```bash
npm run build
```

The static output is written to `web_app/build/` and served by the backend at `/static/`.

---

## Backend

**Requirements:** Python 3.12+

### Setup

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Run (development)

```bash
uvicorn app.main:app --reload
```

The API is available at `http://localhost:8000`.  
The built web app is served at `http://localhost:8000/static/`.

---

## Deploy

`deploy.sh` deploys everything to the Raspberry Pi that runs the server
(`pi@192.168.1.94` by default) from your development machine:

```bash
./deploy.sh
```

It:

1. checks that `firmware/main/version.h` and `backend/app/firmware.py` agree on the version,
2. builds the firmware (`idf.py build`),
3. copies the source to `~/Column-Code` on the Pi and runs `docker compose up -d --build`,
4. waits for the backend to answer `/health`,
5. publishes the firmware image to `~/column-project/ota/app.bin` and confirms the backend is serving it.

Publishing firmware updates every node: each one compares its firmware hash
with the server's every `OTA_CHECK_INTERVAL_MINUTES` and downloads the new
image when it differs. Press **OTA** in the web app to update a node at once.

| Option | Effect |
|---|---|
| `user@host` | Deploy to another host (or set `DEPLOY_HOST`) |
| `--no-firmware` | Deploy the backend and web app only; nodes keep their firmware |
| `--no-server` | Publish firmware only |
| `--no-build` | Publish the existing `firmware/build/column-firmware.bin` without rebuilding |

**Requirements:** key-based SSH access to the Pi, Docker with the compose
plugin on the Pi, `rsync` locally, and ESP-IDF locally unless `--no-build` or
`--no-firmware` is used. The Pi's database and MQTT data live in Docker
volumes and are not touched. `DEPLOY_DIR` and `DEPLOY_OTA_DIR` override the
two directories on the Pi; `DEPLOY_OTA_DIR` must match the path mounted in
`docker-compose.yml`.

---

## Firmware

**Requirements:** ESP-IDF v5.4.1, targeting ESP32-C6

### Install ESP-IDF

Run the provided setup script from the repo root:

```bash
./firmware/setup_idf.sh
```

Then activate the ESP-IDF environment in your shell:

```bash
. ~/esp/esp-idf/export.sh
```

### Configure

```bash
cd firmware
idf.py set-target esp32c6
idf.py menuconfig
```

Under **Column Firmware Configuration** set:

| Option | Description | Default |
|---|---|---|
| `WIFI_SSID` | WiFi network name | `myssid` |
| `WIFI_PASSWORD` | WiFi password | `mypassword` |
| `DISCOVERY_ENABLE` | Find the server via mDNS at startup | enabled |
| `MQTT_BROKER_URL` | Fallback broker URL (used if discovery fails) | `mqtt://192.168.1.1:1883` |
| `SERVER_BASE_URL` | Fallback HTTP/OTA base URL | `http://192.168.1.1:8000` |
| `SERVER_TIMEOUT_MINUTES` | Minutes before light sleep | `10` |
| `WAKEUP_GPIO_PIN` | GPIO pin to wake from sleep | `9` (BOOT button) |
| `WAKEUP_GPIO_ACTIVE_LOW` | Wakeup pin is active low | enabled |
| `SLEEP_CHECKIN_MINUTES` | Check-in interval during a timed sleep, if the server sends none | `30` |
| `SLEEP_MAX_HOURS` | Longest timed sleep accepted | `168` |

### Sleep

**Sleep** in the web app puts a node into light sleep either until its wake
button is pressed, or until a chosen time. Nodes have no clock of their own, so
the server owns the wake time:

| Topic | Direction | Payload | Meaning |
|---|---|---|---|
| `devices/{mac}/cmd` | server → node | `{"sleep": true}` | Sleep until the wake button is pressed |
| `devices/{mac}/cmd` | server → node | `{"sleep_for": 28800, "checkin": 1800}` | Sleep for this many seconds, checking in every `checkin` seconds. Also the reply to a check-in; `sleep_for: 0` means wake now |
| `devices/{mac}/status` | node → server | `{"connected": false, "sleeping": true, "wake_in": 28790}` | Going to sleep (retained) |
| `devices/{mac}/status` | node → server | `{"connected": true, "sleeping": true, "checkin": true, "wake_in": 27000}` | Check-in: "how long is left?" |
| `devices/{mac}/status` | node → server | `{"connected": true, "wake": "timer"}` | Awake again (`timer` or `gpio`) |
| `devices/{mac}/status` | node → server | `{"connected": true, "boot": true, "reset": "panic"}` | First connect after a restart, with the reset reason. If a timed sleep still has time to run, the server sends the node back to sleep |

During a timed sleep the node wakes every check-in interval, rejoins WiFi and
asks the server how long is left. The answer corrects drift in the node's sleep
clock and carries any change made meanwhile, so a wake time can be moved or
cancelled from the web app and takes effect at the next check-in. If the server
does not answer, the node keeps its own countdown and still wakes on time. The
wake button always wakes it immediately.

The default check-in interval is set on the server with the
`SLEEP_CHECKIN_MINUTES` environment variable (default `30`) and can be chosen
per request in the web app (30 minutes to 8 hours) or via the API:

```bash
curl -X POST localhost:8000/clients/sleep/AA:BB:CC:DD:EE:FF -H 'Content-Type: application/json' -d '{"until": "2026-01-01T07:00:00Z", "checkin_minutes": 60}'
```

`DELETE /clients/sleep/{mac}` cancels a timed sleep. `SLEEP_MAX_HOURS`
(default `168`) caps how far ahead a wake time may be.

### Server discovery

Nodes look up `_mqtt._tcp` and `_http._tcp` via mDNS at startup (and on
reconnect/wake) to get the server IP and ports; the last result is cached in
NVS and the Kconfig URLs are the final fallback. The `discovery` service in
`docker-compose.yml` (host networking, Linux) advertises both services.
Test from a simulated device with `python tools/sim_device.py --discover`.
The advertised services must carry a non-empty TXT record: the ESP-IDF mDNS
parser discards any packet containing a zero-length record, so a service with
no TXT properties is never resolved by the nodes.

### Build

```bash
idf.py build
```

This also generates `firmware/build/compile_commands.json` for IDE IntelliSense.

### Flash & Monitor

```bash
idf.py -p /dev/ttyUSB0 flash monitor
```

Replace `/dev/ttyUSB0` with your device's serial port (`/dev/cu.usbserial-*` on macOS).
