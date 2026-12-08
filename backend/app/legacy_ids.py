"""Migration from the device IDs used by firmware up to 1.2.5.

That firmware built its ID from the first six bytes of the ESP32-C6's 8-byte
EUI-64, so a board whose MAC is AA:BB:CC:DD:EE:FF called itself
AA:BB:CC:FF:FE:DD. Boards sharing the DD byte shared an ID. Firmware 1.2.6
uses the real MAC.

When a real MAC is seen for the first time it adopts the display name, cycle
position and colour stored under its legacy ID. A legacy ID may have been
shared, so its record is kept until nothing has published on it for a while. The name
goes to the first board that adopts the record; a second board that shared the
ID gets the cycle position and colour only.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("legacy_ids")

# Longer than the broker takes to publish a dead node's last will (1.5x the
# 120 s keepalive), so the will is not left behind as a retained message.
RETIRE_AFTER = timedelta(minutes=5)
SWEEP_INTERVAL_S = 60


def _octets(mac: str) -> list[str] | None:
    parts = mac.upper().split(":")
    return parts if len(parts) == 6 and all(len(p) == 2 for p in parts) else None


def is_legacy(mac: str) -> bool:
    o = _octets(mac)
    return o is not None and o[3:5] == ["FF", "FE"]


def legacy_id(mac: str) -> str | None:
    """The ID that firmware <= 1.2.5 used for the board with this MAC."""
    o = _octets(mac)
    if o is None or is_legacy(mac):
        return None
    return ":".join(o[:3] + ["FF", "FE", o[3]])


def adopt(mac: str, clients: dict[str, datetime]) -> dict | None:
    """Copy the legacy record of a newly seen MAC onto it. `mac` must already
    have its row in the clients table. Returns the adopted colour, if any."""
    old = legacy_id(mac)
    if old is None or old not in clients:
        return None
    from app import colors, cycle, db

    # The name moves rather than copies: the web app lists devices by name, so
    # two entries must never share one while the legacy record still exists.
    name = db.get_display_name(old)
    db.copy_device_settings(old, mac, name)
    if name:
        db.set_display_name(old, None)

    color = colors._store.get(old)
    if color is not None:
        colors._store[mac] = dict(color)
    cycle.load_from_db()   # the cycle position was copied too
    logger.info("%s adopted settings of legacy ID %s (name=%r)", mac, old, name)
    return color


async def retire_stale(clients: dict[str, datetime]) -> list[str]:
    """Drop legacy IDs that a real MAC has replaced and that have gone quiet."""
    from app import colors, db, sleep
    from app.mqtt import publish

    now = datetime.now(timezone.utc)
    replaced = {legacy_id(m) for m in clients}
    retired = []
    for mac, last_seen in list(clients.items()):
        if not is_legacy(mac) or mac not in replaced:
            continue
        # A sleeping node is quiet but still on the old firmware.
        if now - last_seen < RETIRE_AFTER or sleep.describe(mac) is not None:
            continue
        del clients[mac]
        colors.remove_from_store(mac)
        db.delete_device(mac)
        # Clear what the broker retains for the old ID.
        for sub in ("status", "color"):
            await publish(f"devices/{mac}/{sub}", "", retain=True)
        logger.info("retired legacy ID %s", mac)
        retired.append(mac)
    return retired


async def sweep_loop(clients: dict[str, datetime]) -> None:
    while True:
        await asyncio.sleep(SWEEP_INTERVAL_S)
        try:
            await retire_stale(clients)
        except Exception:
            logger.exception("legacy ID sweep failed")
