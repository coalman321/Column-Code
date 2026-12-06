#pragma once

#include "esp_err.h"

/* Check server for new firmware and update if available. */
esp_err_t ota_check_and_update(const char *server_base_url);

/* Initialize MQTT subscription for OTA update requests.
   Must be called before device_mqtt_start(). */
esp_err_t ota_init_mqtt(const char *server_base_url);

/* Update the server base URL (e.g. after rediscovery). Safe to call anytime. */
void ota_set_server_url(const char *server_base_url);

/* Current server base URL (used by the periodic OTA task). */
const char *ota_get_server_url(void);

/* Manually trigger an OTA update check and download. */
esp_err_t ota_trigger_update(void);
