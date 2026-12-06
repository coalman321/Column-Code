#pragma once

#include <stddef.h>
#include "esp_err.h"

/* Initialise mDNS. Call after WiFi has an IP. */
esp_err_t discovery_init(void);

/* Find the server on the LAN via DNS-SD (_mqtt._tcp and _http._tcp).
   Writes URLs such as "mqtt://192.168.1.5:1883" and "http://192.168.1.5:8000".
   Order: live mDNS query -> NVS cache -> Kconfig fallback URLs.
   Always fills both buffers; returns ESP_OK if discovered or cached,
   ESP_ERR_NOT_FOUND if the Kconfig fallbacks were used. */
esp_err_t discovery_resolve(char *mqtt_url, size_t mqtt_len,
                            char *http_url, size_t http_len);
/* How the last discovery_resolve() found the server: "mdns", "cache"
   (mDNS failed, last known address used) or "fallback" (Kconfig URLs). */
const char *discovery_last_source(void);

