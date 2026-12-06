#pragma once

#include <stdint.h>
#include <stdbool.h>
#include "esp_err.h"

/* Set up the RMT/SK6812 driver and register the MQTT color subscription.
   Must be called before device_mqtt_start(). */
esp_err_t color_init(void);

/* Drive the SK6812 LEDs with the given RGBW values (0-255 each).
   If flicker is true, the brightness will oscillate to simulate candlelight. */
esp_err_t color_apply(uint8_t r, uint8_t g, uint8_t b, uint8_t w, bool flicker);

/* Get the current color. */
void color_get(uint8_t *r, uint8_t *g, uint8_t *b, uint8_t *w);

/* Temporarily disable flicker (useful during OTA updates). */
void color_disable_flicker(void);

/* Blank the LEDs for sleep (true) or restore the last color (false). Colors
   received over MQTT while blanked are remembered and applied on restore. */
void color_set_blanked(bool blanked);
