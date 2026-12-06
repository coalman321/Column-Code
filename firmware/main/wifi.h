#pragma once

#include <stdint.h>
#include "esp_err.h"

esp_err_t wifi_init_sta(void);

/* Stop the radio before light sleep. No reconnect is attempted until
   wifi_resume() is called. */
void wifi_suspend(void);

/* Restart the radio after light sleep and wait up to timeout_ms for an IP.
   Returns ESP_OK once connected, ESP_ERR_TIMEOUT otherwise — in which case
   reconnection keeps being retried in the background. */
esp_err_t wifi_resume(uint32_t timeout_ms);
