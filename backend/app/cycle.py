"""Colour-wheel cycle: every device shows a hue that advances over time.

Devices are spread evenly round the wheel. With N devices listed, the one at
position i shows the base hue plus i * 360 / N, so columns laid out in cycle
order show the whole wheel wiping across them. Every listed device counts,
online or not, so the others keep their hue when one drops out.
"""
import asyncio
import colorsys
import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

logger = logging.getLogger("cycle")

router = APIRouter(prefix="/cycle")

TICK_S = 0.1
REFRESH_S = 1.0   # resend an unchanged colour this often
_STATE_KEY = "cycle"

_cycling = False
_current_hue = 0.0  # 0-360 degrees
_step_size = 1.0  # degrees per second
_brightness = 255  # 0-255
_last_update: datetime | None = None
_cycle_task: asyncio.Task | None = None

_positions: dict[str, int] = {}   # mac -> place in the cycle, where one is set


class CycleConfig(BaseModel):
    step_size: float  # degrees per second


class CycleStatus(BaseModel):
    cycling: bool
    current_hue: float
    step_size: float
    brightness: int  # 0-255


class BrightnessConfig(BaseModel):
    brightness: int = 255  # 0-255


class CycleOrder(BaseModel):
    order: list[str]


# ── Ordering and hue ─────────────────────────────────────────────────────

def ordered_macs(clients) -> list[str]:
    """Devices in cycle order. Those never given a place come last, by MAC."""
    return sorted(
        clients,
        key=lambda mac: (mac not in _positions, _positions.get(mac, 0), mac),
    )


def device_hue(base: float, index: int, count: int) -> float:
    """Hue of the device at `index` of `count`, evenly spaced round the wheel."""
    return (base + index * 360.0 / count) % 360.0


def _hue_to_rgb(hue: float, brightness: int = 255, saturation: float = 1.0, lightness: float = 0.5) -> dict:
    """Convert HSL to RGB (0-255 range) with brightness scaling."""
    h = (hue % 360) / 360.0
    r, g, b = colorsys.hls_to_rgb(h, lightness, saturation)
    brightness_factor = brightness / 255.0
    return {
        "r": int(round(r * 255 * brightness_factor)),
        "g": int(round(g * 255 * brightness_factor)),
        "b": int(round(b * 255 * brightness_factor)),
        "w": 0,
        "flicker": False,
    }


# ── Persistence ──────────────────────────────────────────────────────────

def _status() -> CycleStatus:
    return CycleStatus(cycling=_cycling, current_hue=_current_hue,
                       step_size=_step_size, brightness=_brightness)


def _save_state() -> None:
    from app.db import set_state
    set_state(_STATE_KEY, json.dumps(
        {"cycling": _cycling, "step_size": _step_size, "brightness": _brightness}))


def load_from_db() -> None:
    """Restore cycle order and settings. Call resume() once the loop runs."""
    global _cycling, _step_size, _brightness
    from app.db import get_state, load_cycle_positions
    _positions.clear()
    _positions.update(load_cycle_positions())
    raw = get_state(_STATE_KEY)
    if not raw:
        return
    try:
        state = json.loads(raw)
        _step_size = float(state.get("step_size", _step_size))
        _brightness = max(0, min(255, int(state.get("brightness", _brightness))))
        _cycling = bool(state.get("cycling", False))
    except (ValueError, TypeError, AttributeError):
        logger.warning("ignoring unreadable saved cycle state")


def resume() -> None:
    """Restart the cycle after a backend restart if it was running."""
    global _cycle_task, _last_update
    if _cycling and _cycle_task is None:
        _last_update = datetime.now(timezone.utc)
        _cycle_task = asyncio.create_task(_cycle_loop())


async def shutdown() -> None:
    """Stop the background task without changing the saved state."""
    global _cycle_task
    task, _cycle_task = _cycle_task, None
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


# ── Loop ─────────────────────────────────────────────────────────────────

async def _cycle_loop():
    """Background task that advances the hue and publishes each device's colour."""
    global _current_hue, _last_update
    from app.mqtt import publish
    from app.clients import _clients

    loop = asyncio.get_running_loop()
    next_tick = loop.time()
    sent: dict[str, tuple[dict, float]] = {}   # mac -> (colour, when sent)
    while _cycling:
        try:
            now = datetime.now(timezone.utc)
            if _last_update:
                elapsed = (now - _last_update).total_seconds()
                _current_hue = (_current_hue + _step_size * elapsed) % 360.0
            _last_update = now

            # QoS 0: a lost frame is replaced a tenth of a second later, and
            # it keeps the broker from queueing frames for nodes that are away.
            # At slow speeds most ticks round to the colour already showing,
            # so only changes are sent, plus a repeat every REFRESH_S for a
            # node that missed one or has just woken.
            macs = ordered_macs(_clients)
            tick = loop.time()
            for i, mac in enumerate(macs):
                color = _hue_to_rgb(device_hue(_current_hue, i, len(macs)), _brightness)
                last = sent.get(mac)
                if last and last[0] == color and tick - last[1] < REFRESH_S:
                    continue
                sent[mac] = (color, tick)
                await publish(f"devices/{mac}/color", color, qos=0)
        except Exception:
            logger.exception("cycle loop error")
        # Hold a steady rate whatever the tick itself cost; after a stall,
        # carry on from now instead of sending a burst to catch up.
        next_tick = max(next_tick + TICK_S, loop.time())
        await asyncio.sleep(next_tick - loop.time())


async def _restore_colors() -> None:
    """Put every device back on the colour stored for it."""
    from app.clients import _clients
    from app.colors import _store
    from app.mqtt import publish
    for mac in list(_clients):
        color = _store.get(mac)
        if color is not None:
            await publish(f"devices/{mac}/color", color, retain=True)


# ── Endpoints ────────────────────────────────────────────────────────────

@router.post("/start")
async def start_cycle(config: CycleConfig | None = None) -> CycleStatus:
    """Start the colour-wheel cycle."""
    global _cycling, _step_size, _last_update, _cycle_task
    if config is not None and not _cycling:
        _step_size = config.step_size
    if not _cycling:
        _cycling = True
        _last_update = datetime.now(timezone.utc)
        _cycle_task = asyncio.create_task(_cycle_loop())
        _save_state()
    return _status()


@router.post("/stop")
async def stop_cycle(restore: bool = True) -> CycleStatus:
    """Stop the cycle. With restore, devices go back to their stored colour;
    without, they are left for the caller to set."""
    global _cycling
    if _cycling:
        _cycling = False
        await shutdown()
        _save_state()
        if restore:
            await _restore_colors()
    return _status()


@router.get("/status")
def get_cycle_status() -> CycleStatus:
    return _status()


@router.put("/step-size")
def set_step_size(config: CycleConfig):
    global _step_size
    _step_size = config.step_size
    _save_state()
    return {"step_size": _step_size}


@router.put("/brightness")
def set_brightness(config: BrightnessConfig):
    global _brightness
    _brightness = max(0, min(255, config.brightness))
    _save_state()
    return {"brightness": _brightness}


@router.get("/order")
def get_order():
    """Devices in the order they sit round the colour wheel."""
    from app.clients import _clients
    return {"order": ordered_macs(_clients)}


@router.put("/order")
def set_order(body: CycleOrder):
    """Set the cycle order. Must list every known device exactly once."""
    from app.clients import _clients
    from app.db import save_cycle_order
    order = [mac.upper() for mac in body.order]
    if len(set(order)) != len(order) or set(order) != set(_clients):
        raise HTTPException(status_code=400,
                            detail="order must list every device exactly once")
    save_cycle_order(order)
    _positions.clear()
    _positions.update({mac: i for i, mac in enumerate(order)})
    return {"order": order}
