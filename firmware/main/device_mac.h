#pragma once

#include <stdint.h>
#include <stdio.h>
#include "esp_mac.h"

#define DEVICE_MAC_STR_LEN 18  /* "XX:XX:XX:XX:XX:XX\0" */

/**
 * Fill buf (must be at least DEVICE_MAC_STR_LEN bytes) with the Wi-Fi station
 * MAC address formatted as "XX:XX:XX:XX:XX:XX" (uppercase hex, colon-separated).
 *
 * Do not use esp_efuse_mac_get_default() here: on chips with an 802.15.4 radio
 * (ESP32-C6/H2) it returns an 8-byte EUI-64 with FF:FE inserted after the OUI,
 * so its first six bytes leave only one byte that differs between boards.
 */
static inline void device_mac_get_str(char buf[DEVICE_MAC_STR_LEN])
{
    uint8_t mac[8] = {0};   /* 6 used; sized for the largest MAC type */
    esp_read_mac(mac, ESP_MAC_WIFI_STA);
    snprintf(buf, DEVICE_MAC_STR_LEN, "%02X:%02X:%02X:%02X:%02X:%02X",
             mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
}
