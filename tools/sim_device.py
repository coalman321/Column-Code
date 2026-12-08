#!/usr/bin/env python3
"""
Simulated ESP32 firmware device for testing the Column backend and UI.

Each simulated device connects to the MQTT broker, mirrors the real firmware
behaviour: publishes heartbeats and logs, subscribes to color and command
topics, and sets a Last-Will so the broker marks it offline on disconnect.

Usage:
    python tools/sim_device.py                              # one device, defaults
    python tools/sim_device.py --devices 3                  # three devices
    python tools/sim_device.py --broker 192.168.1.100:1883  # explicit broker
    python tools/sim_device.py --mac AA:BB:CC:DD:EE:FF      # fixed MAC
    python tools/sim_device.py --heartbeat 1 --logs 3
    python tools/sim_device.py --button-wake 120            # "press" the wake button after 2 min asleep

Sleep is simulated too: on {"sleep_for": s, "checkin": s} the device goes
quiet, checks in with the server after every check-in interval, and wakes when
the server says so (or its own deadline passes with no answer).
"""

import argparse
import json
import random
import sys
import threading
import time
from datetime import datetime

import paho.mqtt.client as mqtt

# ── ANSI colours ──────────────────────────────────────────────────────────────
RESET  = "\033[0m"
BOLD   = "\033[1m"
DIM    = "\033[2m"
RED    = "\033[91m"
YELLOW = "\033[93m"
GREEN  = "\033[92m"
CYAN   = "\033[96m"
BLUE   = "\033[94m"
WHITE  = "\033[97m"

LEVEL_COLOR = {
    "DEBUG": DIM + WHITE,
    "INFO":  BLUE,
    "WARN":  YELLOW,
    "ERROR": RED,
}

# ── Fake log pool ─────────────────────────────────────────────────────────────
_LOG_POOL = [
    ("INFO",  "main",      "System initialised"),
    ("INFO",  "wifi",      "Connected to AP, RSSI: -{rssi} dBm"),
    ("INFO",  "ota",       "Firmware up to date"),
    ("INFO",  "heartbeat", "Heartbeat sent"),
    ("INFO",  "sensor",    "Temperature: {temp:.1f} C  Humidity: {hum:.0f}%"),
    ("DEBUG", "main",      "Free heap: {heap} bytes"),
    ("DEBUG", "wifi",      "TX power: {txpow} dBm"),
    ("WARN",  "wifi",      "RSSI below threshold: -{rssi} dBm"),
    ("WARN",  "ota",       "OTA check failed, will retry"),
    ("WARN",  "main",      "Heap fragmentation: {frag}%"),
    ("ERROR", "wifi",      "Connection lost, reconnecting…"),
    ("ERROR", "ota",       "OTA download failed: timeout"),
    ("ERROR", "main",      "Sensor read error: I2C NACK"),
]


def _color_swatch(r: int, g: int, b: int) -> str:
    return f"\033[48;2;{r};{g};{b}m   \033[0m"


def _render_message(template: str) -> str:
    return template.format(
        rssi=random.randint(40, 90),
        temp=random.uniform(18.0, 35.0),
        hum=random.uniform(30, 80),
        heap=random.randint(180_000, 280_000),
        txpow=random.randint(16, 20),
        frag=random.randint(5, 40),
    )


# ── Helpers ───────────────────────────────────────────────────────────────────
def random_mac() -> str:
    octets = [random.randint(0, 255) for _ in range(6)]
    octets[0] = (octets[0] & 0xFE) | 0x02   # locally administered, unicast
    return ":".join(f"{b:02X}" for b in octets)


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _log(mac: str, text: str) -> None:
    print(f"  {DIM}{_now()}{RESET}  {CYAN}{mac}{RESET}  {text}")


def parse_broker(broker_str: str) -> tuple[str, int]:
    """Accept 'host', 'host:port', or 'mqtt://host:port'."""
    s = broker_str.removeprefix("mqtt://")
    if ":" in s:
        host, port = s.rsplit(":", 1)
        return host, int(port)
    return s, 1883


def discover_broker(timeout: float = 5.0) -> tuple[str, int]:
    """Find the MQTT broker via mDNS/DNS-SD (_mqtt._tcp). Needs `zeroconf`."""
    import socket
    from zeroconf import Zeroconf

    zc = Zeroconf()
    try:
        info = zc.get_service_info("_mqtt._tcp.local.", "column._mqtt._tcp.local.",
                                   timeout=int(timeout * 1000))
        if not info or not info.addresses:
            raise SystemExit("mDNS discovery failed: no _mqtt._tcp service found")
        return socket.inet_ntoa(info.addresses[0]), info.port
    finally:
        zc.close()


# ── Simulated device ──────────────────────────────────────────────────────────
class SimDevice:
    def __init__(
        self,
        mac: str,
        broker_host: str,
        broker_port: int,
        heartbeat_interval: float,
        log_interval: float,
        button_wake: float = 0.0,
    ):
        self.mac = mac
        self.firmware_version = "1.2.0-sim"
        self.button_wake = button_wake
        self._asleep = threading.Event()      # set while sleeping (no heartbeats/logs)
        self._reply = threading.Event()       # server answered a check-in
        self._sleep_lock = threading.Lock()
        self._deadline: float | None = None   # monotonic wake time; None = until woken
        self._checkin = 1800.0
        self._battery_pct = random.randint(60, 100)
        self.heartbeat_interval = heartbeat_interval
        self.log_interval = log_interval
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

        self._t_heartbeat = f"devices/{mac}/heartbeat"
        self._t_logs      = f"devices/{mac}/logs"
        self._t_color     = f"devices/{mac}/color"
        self._t_cmd       = f"devices/{mac}/cmd"
        self._t_status    = f"devices/{mac}/status"

        self._client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"sim-{mac}",
        )
        self._client.will_set(
            self._t_status,
            json.dumps({"connected": False}),
            qos=1, retain=True,
        )
        self._client.reconnect_delay_set(min_delay=30, max_delay=120)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._client.connect(broker_host, broker_port, keepalive=60)
        self._client.loop_start()

    # ── MQTT callbacks ────────────────────────────────────────────────────────

    def _on_connect(self, client, userdata, connect_flags, reason_code, properties):
        if reason_code.is_failure:
            _log(self.mac, f"{RED}broker connect failed: {reason_code}{RESET}")
            return
        client.subscribe(self._t_color, qos=1)
        client.subscribe(self._t_cmd,   qos=1)
        status = {"connected": True}
        if self._asleep.is_set():
            status["sleeping"] = True
        client.publish(self._t_status, json.dumps(status), qos=1, retain=True)
        _log(self.mac, f"{GREEN}connected to broker{RESET}")

    def _on_disconnect(self, _client, _userdata, _disconnect_flags, reason_code, _properties):
        _log(self.mac, f"{YELLOW}disconnected ({reason_code}) — will retry with backoff (30–120 s){RESET}")

    def _on_message(self, client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode())
        except Exception:
            payload = {}

        if msg.topic == self._t_color:
            r = payload.get("r", 0)
            g = payload.get("g", 0)
            b = payload.get("b", 0)
            w = payload.get("w", 0)
            swatch = _color_swatch(r, g, b)
            _log(self.mac, f"{CYAN}color{RESET}     {swatch}  "
                           f"R={r:3d} G={g:3d} B={b:3d} W={w:3d}")
        elif msg.topic == self._t_cmd:
            if payload.get("sleep") and not self._asleep.is_set():
                _log(self.mac, f"{YELLOW}cmd{RESET}       sleep until woken")
                self._start_sleep(None, self._checkin)
            if isinstance(payload.get("sleep_for"), (int, float)):
                secs = max(0.0, float(payload["sleep_for"]))
                checkin = max(1.0, float(payload.get("checkin", 1800)))
                _log(self.mac, f"{YELLOW}cmd{RESET}       sleep_for={secs:.0f}s checkin={checkin:.0f}s")
                if self._asleep.is_set():
                    with self._sleep_lock:
                        self._deadline = time.monotonic() + secs
                        self._checkin = checkin
                    self._reply.set()
                elif secs >= 10:
                    self._start_sleep(time.monotonic() + secs, checkin)

    # ── Sleep ─────────────────────────────────────────────────────────────────

    def _start_sleep(self, deadline: float | None, checkin: float) -> None:
        with self._sleep_lock:
            self._deadline = deadline
            self._checkin = checkin
        self._asleep.set()
        threading.Thread(target=self._sleep_loop, daemon=True).start()

    def _status(self, payload: dict, retain: bool) -> None:
        self._client.publish(self._t_status, json.dumps(payload), qos=1, retain=retain)

    def _sleep_loop(self) -> None:
        """Mirror of sleep_now() in firmware/main/heartbeat.c."""
        started = time.monotonic()
        wake = "gpio"
        while not self._stop.is_set():
            with self._sleep_lock:
                deadline, checkin = self._deadline, self._checkin
            timed = deadline is not None
            remaining = (deadline - time.monotonic()) if timed else 0.0
            if timed and remaining < 10:
                wake = "timer"
                break

            announce = {"connected": False, "sleeping": True}
            if timed:
                announce["wake_in"] = int(remaining)
            self._status(announce, retain=True)
            chunk = min(remaining, checkin) if timed else None
            button = None
            if self.button_wake > 0:
                button = max(0.0, started + self.button_wake - time.monotonic())
            nap = min(x for x in (chunk, button, 3600.0) if x is not None)
            _log(self.mac, f"{DIM}asleep{RESET}    napping {nap:.0f}s"
                           + (f" of {remaining:.0f}s" if timed else " (until woken)"))
            if self._stop.wait(nap):
                return
            if button is not None and time.monotonic() >= started + self.button_wake:
                _log(self.mac, f"{YELLOW}button{RESET}    wake button pressed")
                break
            if not timed:
                continue

            # Check in: ask the server how long is really left.
            answered = False
            for _ in range(3):
                self._reply.clear()
                with self._sleep_lock:
                    left = max(0, int(self._deadline - time.monotonic()))
                self._status({"connected": True, "sleeping": True,
                              "checkin": True, "wake_in": left}, retain=False)
                if self._reply.wait(3):
                    answered = True
                    break
            if not answered:
                _log(self.mac, f"{YELLOW}checkin{RESET}   no reply — keeping local wake time")

        self._asleep.clear()
        self._status({"connected": True, "wake": wake}, retain=True)
        _log(self.mac, f"{GREEN}awake{RESET}     ({wake})")

    # ── Background threads ────────────────────────────────────────────────────

    def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            if self._asleep.is_set():
                self._stop.wait(0.2)
                continue
            # Slowly drain, then "recharge", so the UI shows changing values.
            if random.random() < 0.05:
                self._battery_pct = self._battery_pct - 1 if self._battery_pct > 5 else 100
            pct = self._battery_pct
            mv = int(3300 + (pct / 100) * 900)  # ~3.3 V empty .. 4.2 V full
            # Charge rate in %/hr as the MAX17048 reports it: about zero when
            # full, otherwise a steady drain.
            rate = 0.0 if pct >= 99 else round(random.uniform(-12.0, -8.0), 1)
            payload = {
                "battery_percent": pct,
                "battery_mv": mv,
                "battery_rate": rate,
                "firmware_version": self.firmware_version,
            }
            self._client.publish(self._t_heartbeat, json.dumps(payload), qos=1)
            _log(self.mac, f"{GREEN}heartbeat{RESET} → {pct}% {mv} mV  v{self.firmware_version}")
            self._stop.wait(self.heartbeat_interval)

    def _log_loop(self) -> None:
        while not self._stop.is_set():
            if self._asleep.is_set():
                self._stop.wait(0.2)
                continue
            level, tag, template = random.choice(_LOG_POOL)
            message = _render_message(template)
            self._client.publish(
                self._t_logs,
                json.dumps({"level": level, "tag": tag, "message": message}),
                qos=0,
            )
            color = LEVEL_COLOR.get(level, WHITE)
            _log(self.mac, f"{color}{level:<5}{RESET}  [{tag}] {message}")
            self._stop.wait(self.log_interval)

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self) -> None:
        for target in (self._heartbeat_loop, self._log_loop):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        # Publish a clean offline status before disconnecting.
        self._client.publish(self._t_status, json.dumps({"connected": False}),
                             qos=1, retain=True)
        self._client.disconnect()
        self._client.loop_stop()


# ── Entry point ───────────────────────────────────────────────────────────────
def main() -> None:
    parser = argparse.ArgumentParser(description="Simulate ESP32 firmware devices")
    parser.add_argument("--broker",    default="localhost:1883",
                        help="MQTT broker address, host:port or mqtt://host:port "
                             "(default: localhost:1883)")
    parser.add_argument("--devices",   type=int, default=1,
                        help="Number of devices to simulate (default: 1)")
    parser.add_argument("--mac",       default=None,
                        help="Fixed MAC for the first device (random if omitted)")
    parser.add_argument("--heartbeat", type=float, default=1.0,
                        help="Heartbeat publish interval in seconds (default: 1)")
    parser.add_argument("--logs",      type=float, default=5.0,
                        help="Log publish interval in seconds (default: 5)")
    parser.add_argument("--button-wake", type=float, default=0.0,
                        help="Seconds asleep before a simulated wake-button press (0 = never)")
    parser.add_argument("--discover",  action="store_true",
                        help="Find the broker via mDNS (_mqtt._tcp) instead of --broker")
    args = parser.parse_args()

    if args.discover:
        broker_host, broker_port = discover_broker()
    else:
        broker_host, broker_port = parse_broker(args.broker)

    macs = []
    for i in range(args.devices):
        if i == 0 and args.mac:
            macs.append(args.mac.upper())
        else:
            macs.append(random_mac())

    print(f"\n{BOLD}Column device simulator{RESET}")
    print(f"  broker    : {broker_host}:{broker_port}")
    print(f"  devices   : {args.devices}")
    print(f"  heartbeat : every {args.heartbeat}s  (offline threshold: 10s)")
    print(f"  logs      : every {args.logs}s")
    print(f"  MACs      : {', '.join(macs)}")
    print(f"\n{DIM}Press Ctrl-C to stop{RESET}\n")

    devices = [
        SimDevice(mac, broker_host, broker_port, args.heartbeat, args.logs,
                  args.button_wake)
        for mac in macs
    ]

    # Stagger start times slightly so output isn't perfectly synchronised.
    for i, device in enumerate(devices):
        time.sleep(i * 0.2)
        device.start()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print(f"\n{DIM}Stopping…{RESET}")
        for device in devices:
            device.stop()
        sys.exit(0)


if __name__ == "__main__":
    main()
