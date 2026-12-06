#!/usr/bin/env python3
"""Advertise the Column server on the LAN via mDNS / DNS-SD.

Registers:
  _mqtt._tcp  (MQTT_BROKER_PORT, default 1883)
  _http._tcp  (HTTP_PORT, default 8000; OTA + API)

Firmware nodes look these up at startup to find the server IP and ports.
Run on the server host (docker-compose uses network_mode: host).
Set ADVERTISE_IP to override the auto-detected LAN address.
"""
import os
import signal
import socket
import threading

from zeroconf import IPVersion, ServiceInfo, Zeroconf

NAME = os.environ.get("DISCOVERY_NAME", "column")
MQTT_PORT = int(os.environ.get("MQTT_BROKER_PORT", "1883"))
HTTP_PORT = int(os.environ.get("HTTP_PORT", "8000"))


def lan_ip() -> str:
    """IP of the interface used for the default route (no packets sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    finally:
        s.close()


def main() -> None:
    ip = os.environ.get("ADVERTISE_IP") or lan_ip()
    addr = socket.inet_aton(ip)
    server = f"{NAME}.local."

    # The TXT record must not be empty: with no properties zeroconf sends a
    # zero-length TXT, and the ESP-IDF mDNS parser drops the whole packet when
    # it meets a zero-length record, so nodes never see the port and address.
    props = {"name": NAME}
    infos = [
        ServiceInfo("_mqtt._tcp.local.", f"{NAME}._mqtt._tcp.local.",
                    addresses=[addr], port=MQTT_PORT, server=server,
                    properties=props),
        ServiceInfo("_http._tcp.local.", f"{NAME}._http._tcp.local.",
                    addresses=[addr], port=HTTP_PORT, server=server,
                    properties=props),
    ]

    zc = Zeroconf(ip_version=IPVersion.V4Only)
    for info in infos:
        zc.register_service(info)
    print(f"advertising {NAME}: mqtt={ip}:{MQTT_PORT} http={ip}:{HTTP_PORT}", flush=True)

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait()

    for info in infos:
        zc.unregister_service(info)
    zc.close()


if __name__ == "__main__":
    main()
