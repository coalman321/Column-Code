import json
from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Body, HTTPException

router = APIRouter(prefix="/clients")

# Nodes send a heartbeat every 5 s (CONFIG_HEARTBEAT_INTERVAL_SECONDS in the
# firmware); one is offline once three in a row have been missed.
OFFLINE_AFTER = timedelta(seconds=15)

# The board has no charger-status pin, so charging is inferred from the fuel
# gauge's charge rate (%/hr). Rates inside the dead band count as no change.
CHARGE_RATE_DEAD_BAND = 0.5
FULL_PERCENT = 95


def charge_state(percent: int | None, rate: float | None) -> str | None:
    """"charging", "discharging", "full" or "idle"; None if the firmware does
    not report a rate. "full" cannot tell a full battery on USB from a full
    battery that is barely being used, and a node drawing more than the
    charger supplies reads as "discharging" even while plugged in."""
    if rate is None:
        return None
    if rate >= CHARGE_RATE_DEAD_BAND:
        return "charging"
    if rate <= -CHARGE_RATE_DEAD_BAND:
        return "discharging"
    return "full" if percent is not None and percent >= FULL_PERCENT else "idle"

_clients: dict[str, datetime] = {}   # mac -> last_seen (UTC)

# Every node sends a heartbeat each second. Writing each one to the database
# stalls the event loop on the Pi's storage once there are a couple of dozen
# nodes, so the latest values are held here and written out only when they
# matter after a restart: last-seen and battery once a minute, firmware
# version when it changes.
PERSIST_EVERY = timedelta(seconds=60)
_battery: dict[str, dict] = {}             # mac -> latest battery reading
_fw_version: dict[str, str] = {}           # mac -> version last written
_seen_saved: dict[str, datetime] = {}      # mac -> last_seen last written
_battery_saved: dict[str, datetime] = {}   # mac -> time battery last written


def _battery_status(mac: str) -> dict | None:
    """Latest battery reading: live if a heartbeat has come in since startup,
    otherwise what was last stored."""
    if mac in _battery:
        return _battery[mac]
    from app.db import load_battery_status
    return load_battery_status(mac)


def _forget(mac: str) -> None:
    for cache in (_battery, _fw_version, _seen_saved, _battery_saved):
        cache.pop(mac, None)


def load_from_db() -> None:
    from app.db import load_all_clients
    for row in load_all_clients():
        _clients[row["mac"]] = datetime.fromisoformat(row["last_seen"])


# ── MQTT callbacks (called from mqtt.py dispatcher) ───────────────────────

async def _on_new_client(mac: str) -> None:
    """First sight of a device: carry over what was stored under the ID its
    old firmware used (see legacy_ids), else give it the last colour set."""
    from app import legacy_ids
    from app.colors import get_last_color
    from app.mqtt import publish
    color = legacy_ids.adopt(mac, _clients) or get_last_color()
    if color is not None:
        await publish(f"devices/{mac}/color", color, retain=True)


async def on_mqtt_heartbeat(mac: str, data: str = "") -> None:
    is_new = mac not in _clients
    now = datetime.now(timezone.utc)
    _clients[mac] = now
    from app.db import save_client, save_battery_status, save_firmware_version
    if is_new or now - _seen_saved.get(mac, now - PERSIST_EVERY) >= PERSIST_EVERY:
        save_client(mac, now)
        _seen_saved[mac] = now
    if is_new:
        await _on_new_client(mac)
    from app import sleep
    sleep.on_awake(mac)

    # Parse battery data and firmware version from heartbeat
    if data:
        try:
            payload = json.loads(data)
            if "battery_percent" in payload and "battery_mv" in payload:
                rate = payload.get("battery_rate")
                if isinstance(rate, bool) or not isinstance(rate, (int, float)):
                    rate = None
                _battery[mac] = {
                    "mac": mac,
                    "battery_percent": payload["battery_percent"],
                    "battery_mv": payload["battery_mv"],
                    "rate": rate,
                    "last_updated": now.isoformat(),
                }
                saved = _battery_saved.get(mac)
                if saved is None or now - saved >= PERSIST_EVERY:
                    save_battery_status(mac, payload["battery_percent"],
                                        payload["battery_mv"], rate)
                    _battery_saved[mac] = now
            version = payload.get("firmware_version")
            if version is not None and _fw_version.get(mac) != version:
                save_firmware_version(mac, version)
                _fw_version[mac] = version
        except Exception:
            pass


async def on_mqtt_status(mac: str, data: str) -> None:
    try:
        payload = json.loads(data)
    except Exception:
        return
    if not isinstance(payload, dict):
        return
    from app import sleep
    if await sleep.on_status(mac, payload):
        return   # asleep or checking in — not online
    if not payload.get("connected"):
        return
    is_new = mac not in _clients
    now = datetime.now(timezone.utc)
    _clients[mac] = now
    from app.db import save_client
    save_client(mac, now)
    if is_new:
        await _on_new_client(mac)


# ── HTTP endpoints (frontend-facing) ─────────────────────────────────────

@router.get("/battery/{mac}")
def get_battery(mac: str):
    """Get battery status for a device."""
    status = _battery_status(mac.upper())
    if not status:
        raise HTTPException(status_code=404, detail="Battery status not found")
    status = dict(status)
    status["charge_state"] = charge_state(status["battery_percent"], status["rate"])
    return status


@router.get("/name/{mac}")
def get_display_name(mac: str):
    """Get the display name for a device."""
    from app.db import get_display_name
    mac = mac.upper()
    name = get_display_name(mac)
    return {"mac": mac, "display_name": name}


@router.put("/name/{mac}")
def set_display_name(mac: str, body: dict):
    """Set or clear the display name for a device."""
    from app.db import set_display_name
    mac = mac.upper()
    if mac not in _clients:
        raise HTTPException(status_code=404, detail="Unknown client")
    name = body.get("name")
    set_display_name(mac, name)
    return {"mac": mac, "display_name": name}


@router.post("/blink/{mac}", status_code=204)
async def request_blink(mac: str) -> None:
    """Send a blink request to a device (rapid green flash for 5 seconds)."""
    mac = mac.upper()
    if mac not in _clients:
        raise HTTPException(status_code=404, detail="Unknown client")
    from app.mqtt import publish
    await publish(f"devices/{mac}/cmd", {"blink": True})


@router.post("/sleep/{mac}")
async def request_sleep(mac: str, body: dict | None = Body(default=None)):
    """Put a device to sleep.

    With no body it sleeps until its wake button is pressed. With
    {"until": "<ISO 8601>", "checkin_minutes": N} it sleeps until that time,
    checking in every N minutes (default SLEEP_CHECKIN_MINUTES). Posting a new
    time to a device that is already asleep changes its wake time; it takes
    effect at the next check-in."""
    mac = mac.upper()
    if mac not in _clients:
        raise HTTPException(status_code=404, detail="Unknown client")
    from app import sleep
    try:
        until, checkin_s = sleep.parse_request(body)
        return await sleep.request(mac, until, checkin_s)
    except sleep.SleepError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


@router.delete("/sleep/{mac}")
def cancel_sleep(mac: str):
    """Cancel a timed sleep; the device wakes at its next check-in."""
    mac = mac.upper()
    if mac not in _clients:
        raise HTTPException(status_code=404, detail="Unknown client")
    from app import sleep
    try:
        return sleep.cancel(mac)
    except sleep.SleepError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


@router.delete("/{mac}", status_code=204)
def delete_client(mac: str) -> None:
    mac = mac.upper()
    if mac not in _clients:
        raise HTTPException(status_code=404, detail="Unknown client")
    del _clients[mac]
    _forget(mac)
    from app import sleep
    sleep.forget(mac)
    from app.colors import remove_from_store
    from app.db import delete_color, delete_client as db_delete_client
    remove_from_store(mac)
    delete_color(mac)
    db_delete_client(mac)


@router.get("/")
@router.get("")
def list_clients():
    """List all devices (lightweight - just display name and connection status)."""
    from app.db import get_display_name
    from app import sleep
    now = datetime.now(timezone.utc)
    devices = []
    from app import cycle
    for mac in cycle.ordered_macs(_clients):
        ts = _clients[mac]
        display_name = get_display_name(mac)
        devices.append({
            "name": display_name or mac,  # use display_name if set, otherwise MAC
            "mac": mac,
            "connected": (now - ts) < OFFLINE_AFTER,
            "sleep": sleep.describe(mac),
        })
    return devices


def _find_mac_by_name(name: str) -> str | None:
    """Find MAC by display_name or return MAC if exact match."""
    from app.db import get_display_name
    name_upper = name.upper()

    # Check if it's a direct MAC match
    if name_upper in _clients:
        return name_upper

    # Check if it's a display_name match
    for mac in list(_clients):
        display_name = get_display_name(mac)
        if display_name and display_name.lower() == name.lower():
            return mac

    return None


@router.get("/{name}")
def get_device_info(name: str):
    """Get full device info by display_name or MAC."""
    from app.db import get_display_name, get_firmware_version
    from app.colors import get_color
    from app import sleep

    mac = _find_mac_by_name(name)
    if not mac:
        raise HTTPException(status_code=404, detail="Device not found")

    now = datetime.now(timezone.utc)
    ts = _clients[mac]
    batt = _battery_status(mac)
    color = get_color(mac)
    fw_version = get_firmware_version(mac)

    return {
        "mac": mac,
        "display_name": get_display_name(mac),
        "connected": (now - ts) < OFFLINE_AFTER,
        "last_seen": ts.isoformat(),
        "battery_percent": batt["battery_percent"] if batt else None,
        "battery_mv": batt["battery_mv"] if batt else None,
        "battery_rate": batt["rate"] if batt else None,
        "charge_state": charge_state(batt["battery_percent"], batt["rate"]) if batt else None,
        "color": color,
        "firmware_version": fw_version,
        "sleep": sleep.describe(mac),
    }
