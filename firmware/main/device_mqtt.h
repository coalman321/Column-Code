#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"

typedef void (*mqtt_msg_handler_t)(const char *topic, int topic_len,
                                   const char *data,  int data_len);

/* Register a subscription handler before calling device_mqtt_start().
   The handler is invoked from the MQTT task context when a matching message
   arrives. topic_filter must be a stable (static) string. */
void device_mqtt_subscribe(const char *topic_filter, int qos,
                           mqtt_msg_handler_t handler);

/* Connect to the broker and begin processing messages.
   Automatically reconnects on disconnect (handled by esp_mqtt_client). */
esp_err_t device_mqtt_start(const char *broker_url);

/* Publish payload to topic. Returns ESP_OK if the message was queued. */
esp_err_t device_mqtt_publish(const char *topic, const char *payload,
                              int qos, int retain);

/* Returns true if the client is currently connected to the broker. */
bool device_mqtt_is_connected(void);

/* Publish payload to this device's devices/{mac}/status topic (QoS 1). */
esp_err_t device_mqtt_publish_status(const char *payload, int retain);

/* While set, the status published on (re)connect carries "sleeping":true so
   the server knows the node is only awake for a sleep check-in. */
/* Publish on the status topic at QoS 1 and wait until the broker has
   acknowledged it. Use before switching the radio off: a message that is only
   queued is lost when WiFi stops. Returns false on timeout or if not connected. */
bool device_mqtt_publish_status_wait(const char *payload, int retain,
                                     uint32_t timeout_ms);

void device_mqtt_set_sleeping(bool sleeping);

/* Stop the MQTT client (cancels reconnect timers) before light sleep. */
void device_mqtt_suspend(void);

/* Restart the client after waking: rediscovers the server, then waits up to
   timeout_ms for the broker connection. Returns true if connected; if not,
   the usual backoff reconnect keeps trying in the background. */
bool device_mqtt_resume(uint32_t timeout_ms);
