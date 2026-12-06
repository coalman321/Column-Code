"""Sleep schedules for firmware nodes.

A node has no wall clock, so the server owns the wake time. A timed sleep is
sent as a duration ({"sleep_for": s, "checkin": s} on devices/{mac}/cmd); the
node then sleeps in chunks and checks in on devices/{mac}/status after each
one. Every check-in is answered with the time really left, which corrects the
node's clock drift and lets the wake time be changed or cancelled while the
node is asleep.

States:
  pending   command sent, node has not confirmed it is going to sleep
  sleeping  node confirmed (or checked in) and is asleep
  waking    sleep cancelled; the node is told to wake at its next check-in
"""
import json
import logging
import os
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("sleep")

DEFAULT_CHECKIN_MINUTES = int(os.getenv("SLEEP_CHECKIN_MINUTES", "30"))
MIN_CHECKIN_MINUTES = 1
MAX_CHECKIN_MINUTES = 720
MAX_SLEEP = timedelta(hours=int(os.getenv("SLEEP_MAX_HOURS", "168")))
MIN_SLEEP = timedelta(seconds=30)

# A node keeps heartbeating for up to one heartbeat interval after the command
# is sent; only treat heartbeats as "it never went to sleep" after this long.
PENDING_GRACE = timedelta(seconds=90)
# Closer to the wake time than this at a check-in: wake now rather than nap.
WAKE_SLACK = timedelta(seconds=15)

_state: dict[str, dict] = {}   # mac -> schedule (see _new)


class SleepError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _save(mac: str) -> None:
    from app.db import save_sleep_state
    st = _state.get(mac)
    save_sleep_state(mac, json.dumps(st) if st else None)


def _clear(mac: str) -> None:
    if _state.pop(mac, None) is not None:
        _save(mac)


def _until(st: dict) -> datetime | None:
    return datetime.fromisoformat(st["until"]) if st.get("until") else None


def load_from_db() -> None:
    from app.db import load_all_sleep_states
    for mac, raw in load_all_sleep_states().items():
        try:
            _state[mac] = json.loads(raw)
        except Exception:
            pass


def forget(mac: str) -> None:
    _clear(mac)


def describe(mac: str) -> dict | None:
    """Schedule as shown to the frontend, or None if the node is not asleep."""
    st = _state.get(mac)
    if st is None:
        return None
    until = _until(st)
    next_checkin = None
    if until is not None and st.get("last_contact"):
        # The node is still on the interval it was last sent, even if a
        # different one has been requested since.
        interval = st.get("node_checkin_s") or st["checkin_s"]
        nxt = datetime.fromisoformat(st["last_contact"]) + timedelta(seconds=interval)
        next_checkin = min(nxt, until).isoformat()
    return {
        "state": st["state"],
        "until": st.get("until"),
        "checkin_minutes": st["checkin_s"] // 60,
        "next_checkin": next_checkin,
    }


def parse_request(body: dict | None) -> tuple[datetime | None, int]:
    """Validate a sleep request body -> (until, checkin_seconds)."""
    body = body or {}
    checkin_min = body.get("checkin_minutes", DEFAULT_CHECKIN_MINUTES)
    if (isinstance(checkin_min, bool) or not isinstance(checkin_min, int)
            or not MIN_CHECKIN_MINUTES <= checkin_min <= MAX_CHECKIN_MINUTES):
        raise SleepError(422, f"checkin_minutes must be an integer between "
                              f"{MIN_CHECKIN_MINUTES} and {MAX_CHECKIN_MINUTES}")

    raw = body.get("until")
    if raw is None:
        return None, checkin_min * 60
    try:
        until = datetime.fromisoformat(str(raw))
    except ValueError:
        raise SleepError(422, "until must be an ISO 8601 timestamp")
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    until = until.astimezone(timezone.utc)

    delta = until - _now()
    if delta < MIN_SLEEP:
        raise SleepError(422, "until must be at least 30 seconds in the future")
    if delta > MAX_SLEEP:
        hours = int(MAX_SLEEP.total_seconds() // 3600)
        raise SleepError(422, f"until must be within {hours} hours")
    return until, checkin_min * 60


async def request(mac: str, until: datetime | None, checkin_s: int) -> dict:
    """Put a node to sleep, or change the wake time of one already asleep."""
    from app.mqtt import publish
    now = _now()
    st = _state.get(mac)
    asleep = st is not None and st["state"] in ("sleeping", "waking")

    if asleep:
        if _until(st) is None:
            raise SleepError(409, "Node is asleep until its wake button is pressed")
        if until is None:
            raise SleepError(409, "Node is already asleep; give a wake time to change it")
        # Nothing to send: the node picks the new time up at its next check-in.
        st.update(state="sleeping", until=until.isoformat(), checkin_s=checkin_s)
        _save(mac)
        return describe(mac)

    _state[mac] = {
        "state": "pending",
        "until": until.isoformat() if until else None,
        "checkin_s": checkin_s,
        "node_checkin_s": None if until is None else checkin_s,
        "requested_at": now.isoformat(),
        "last_contact": None,
    }
    _save(mac)
    if until is None:
        await publish(f"devices/{mac}/cmd", {"sleep": True})
    else:
        await publish(f"devices/{mac}/cmd", {
            "sleep_for": int((until - now).total_seconds()),
            "checkin": checkin_s,
        })
    return describe(mac)


def cancel(mac: str) -> dict | None:
    """Cancel a timed sleep. The node wakes at its next check-in."""
    st = _state.get(mac)
    if st is None:
        raise SleepError(404, "Node has no sleep scheduled")
    if _until(st) is None:
        raise SleepError(409, "Node is asleep until its wake button is pressed")
    st["state"] = "waking"
    _save(mac)
    return describe(mac)


def on_awake(mac: str) -> None:
    """The node showed it is awake (heartbeat, or a non-sleeping status)."""
    st = _state.get(mac)
    if st is None:
        return
    if st["state"] == "pending":
        age = _now() - datetime.fromisoformat(st["requested_at"])
        if age < PENDING_GRACE:
            return   # still on its way down
        logger.warning("%s never went to sleep — dropping schedule", mac)
    _clear(mac)


async def _resume_after_boot(mac: str, payload: dict) -> bool:
    """The node restarted (crash, brownout, power cycle) rather than waking.
    If its timed sleep still has time to run, send it straight back; a restart
    wipes the node's own copy of the plan. Returns True if it was re-sent."""
    from app.mqtt import publish
    st = _state.get(mac)
    until = _until(st) if st else None
    now = _now()
    if st is None or st["state"] == "waking" or until is None \
            or until - now <= max(WAKE_SLACK, MIN_SLEEP):
        return False
    remaining = int((until - now).total_seconds())
    logger.warning("%s restarted (%s) with %d s of sleep left — sending it back",
                   mac, payload.get("reset", "?"), remaining)
    # "pending" so the heartbeats it sends on its way down do not clear this.
    st.update(state="pending", requested_at=now.isoformat(),
              last_contact=now.isoformat(), node_checkin_s=st["checkin_s"])
    _save(mac)
    await publish(f"devices/{mac}/cmd",
                  {"sleep_for": remaining, "checkin": st["checkin_s"]})
    return True


async def on_status(mac: str, payload: dict) -> bool:
    """Handle a devices/{mac}/status message. Returns True if it was a
    sleep message (the node is not to be treated as online)."""
    from app.mqtt import publish
    if not payload.get("sleeping"):
        if payload.get("boot") and await _resume_after_boot(mac, payload):
            return True
        if payload.get("connected"):
            if payload.get("wake"):
                logger.info("%s woke (%s)", mac, payload["wake"])
            on_awake(mac)
        return False

    now = _now()
    st = _state.get(mac)

    if payload.get("checkin"):
        until = _until(st) if st else None
        if st is None or st["state"] == "waking" or until is None \
                or until - now <= WAKE_SLACK:
            await publish(f"devices/{mac}/cmd", {"sleep_for": 0})
            _clear(mac)
            logger.info("%s checked in — told to wake", mac)
        else:
            remaining = int((until - now).total_seconds())
            await publish(f"devices/{mac}/cmd",
                          {"sleep_for": remaining, "checkin": st["checkin_s"]})
            st.update(state="sleeping", last_contact=now.isoformat(),
                      node_checkin_s=st["checkin_s"])
            _save(mac)
            logger.info("%s checked in — %d s left (node thought %s)",
                        mac, remaining, payload.get("wake_in"))
    elif not payload.get("connected"):
        # Going-to-sleep announcement (retained).
        if st is None:
            # e.g. the node's own server-unreachable timeout
            st = _state[mac] = {
                "state": "sleeping", "until": None,
                "checkin_s": DEFAULT_CHECKIN_MINUTES * 60,
                "requested_at": now.isoformat(), "last_contact": None,
            }
        if st["state"] == "pending":
            st["state"] = "sleeping"
        st["last_contact"] = now.isoformat()
        _save(mac)
    # connected + sleeping without checkin: reconnect during a check-in; ignore.
    return True
