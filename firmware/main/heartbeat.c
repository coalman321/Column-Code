#include "heartbeat.h"

#include <string.h>
#include <stdbool.h>
#include <math.h>
#include "esp_log.h"
#include "esp_sleep.h"
#include "esp_timer.h"
#include "driver/gpio.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "cJSON.h"
#include "device_mac.h"
#include "device_mqtt.h"
#include "color.h"
#include "battery.h"
#include "version.h"
#include "wifi.h"
#include "crashlog.h"

static const char *TAG = "heartbeat";

static char s_heartbeat_topic[64];   /* "devices/{mac}/heartbeat" */
static char s_cmd_topic[64];          /* "devices/{mac}/cmd"       */
static volatile bool s_sleep_requested = false;
static volatile bool s_blink_requested = false;

/* How often the heartbeat task looks for a blink or sleep request. */
#define REQUEST_POLL_MS 100

/* ── Timed sleep ─────────────────────────────────────────────────────────
   The node has no wall clock, so the server sends a duration ("sleep_for")
   and the node tracks a deadline on its own monotonic timer, which keeps
   running through light sleep. It sleeps in chunks of at most the check-in
   interval; after each chunk it reconnects and asks the server how long is
   really left, which corrects sleep-clock drift and lets the server change or
   cancel the wake time. With no answer it carries on with its own deadline. */
#define US_PER_S                 1000000LL
#define MIN_SLEEP_S              10      /* shorter than this: just stay awake */
#define MIN_CHECKIN_S            60
#define MAX_SLEEP_S              ((int64_t)CONFIG_SLEEP_MAX_HOURS * 3600)
#define DEFAULT_CHECKIN_S        ((int64_t)CONFIG_SLEEP_CHECKIN_MINUTES * 60)
#define WIFI_RESUME_TIMEOUT_MS   20000
#define MQTT_RESUME_TIMEOUT_MS   10000
#define CHECKIN_REPLY_TIMEOUT_MS 3000    /* per attempt */
#define CHECKIN_ATTEMPTS         3
#define SLEEP_ANNOUNCE_TIMEOUT_MS 2000

static portMUX_TYPE  s_sleep_mux   = portMUX_INITIALIZER_UNLOCKED;
static int64_t       s_deadline_us = 0;   /* esp_timer time to wake; 0 = until woken */
static int64_t       s_checkin_us  = 0;
static volatile bool s_reply_seen  = false;
static volatile bool s_asleep      = false;  /* inside the sleep loop */

static void set_sleep_plan(int64_t deadline_us, int64_t checkin_us)
{
    taskENTER_CRITICAL(&s_sleep_mux);
    s_deadline_us = deadline_us;
    s_checkin_us  = checkin_us;
    taskEXIT_CRITICAL(&s_sleep_mux);
}

static void get_sleep_plan(int64_t *deadline_us, int64_t *checkin_us)
{
    taskENTER_CRITICAL(&s_sleep_mux);
    *deadline_us = s_deadline_us;
    *checkin_us  = s_checkin_us;
    taskEXIT_CRITICAL(&s_sleep_mux);
}

static void configure_wakeup_gpio(void)
{
    gpio_config_t io_conf = {
        .pin_bit_mask  = (1ULL << CONFIG_WAKEUP_GPIO_PIN),
        .mode          = GPIO_MODE_INPUT,
        .pull_up_en    = CONFIG_WAKEUP_GPIO_ACTIVE_LOW ? GPIO_PULLUP_ENABLE
                                                       : GPIO_PULLUP_DISABLE,
        .pull_down_en  = CONFIG_WAKEUP_GPIO_ACTIVE_LOW ? GPIO_PULLDOWN_DISABLE
                                                       : GPIO_PULLDOWN_ENABLE,
        .intr_type     = GPIO_INTR_DISABLE,
    };
    ESP_ERROR_CHECK(gpio_config(&io_conf));

    gpio_int_type_t level = CONFIG_WAKEUP_GPIO_ACTIVE_LOW
                            ? GPIO_INTR_LOW_LEVEL : GPIO_INTR_HIGH_LEVEL;
    ESP_ERROR_CHECK(gpio_wakeup_enable(CONFIG_WAKEUP_GPIO_PIN, level));
    ESP_ERROR_CHECK(esp_sleep_enable_gpio_wakeup());
}

void heartbeat_request_sleep(void)
{
    if (s_asleep) return;   /* never downgrade a timed sleep in progress */
    set_sleep_plan(0, 0);
    s_sleep_requested = true;
}

static void on_cmd_message(const char *topic, int topic_len,
                           const char *data,  int data_len)
{
    char buf[128];
    int copy = data_len < (int)sizeof(buf) - 1 ? data_len : (int)sizeof(buf) - 1;
    memcpy(buf, data, copy);
    buf[copy] = '\0';

    cJSON *root = cJSON_Parse(buf);
    if (!root) return;

    cJSON *js_sleep = cJSON_GetObjectItem(root, "sleep");
    if (cJSON_IsTrue(js_sleep) && !s_asleep) {
        set_sleep_plan(0, 0);
        s_sleep_requested = true;
        ESP_LOGI(TAG, "server requested sleep via MQTT");
    }

    /* {"sleep_for": seconds, "checkin": seconds} — timed sleep, also the
       server's answer to a check-in. sleep_for 0 means "wake up now". */
    cJSON *js_for = cJSON_GetObjectItem(root, "sleep_for");
    if (cJSON_IsNumber(js_for)) {
        int64_t now = esp_timer_get_time();
        int64_t secs = (int64_t)js_for->valuedouble;
        if (secs < 0) secs = 0;
        if (secs > MAX_SLEEP_S) secs = MAX_SLEEP_S;

        cJSON *js_ci = cJSON_GetObjectItem(root, "checkin");
        int64_t checkin = cJSON_IsNumber(js_ci) ? (int64_t)js_ci->valuedouble
                                                : DEFAULT_CHECKIN_S;
        if (checkin < MIN_CHECKIN_S) checkin = MIN_CHECKIN_S;

        if (s_asleep || secs >= MIN_SLEEP_S) {
            set_sleep_plan(now + secs * US_PER_S, checkin * US_PER_S);
            s_reply_seen = true;
            if (!s_asleep) s_sleep_requested = true;
            ESP_LOGI(TAG, "server: sleep for %lld s, check in every %lld s",
                     (long long)secs, (long long)checkin);
        }
    }

    cJSON *js_blink = cJSON_GetObjectItem(root, "blink");
    if (cJSON_IsTrue(js_blink)) {
        s_blink_requested = true;
        ESP_LOGI(TAG, "server requested blink via MQTT");
    }

    cJSON_Delete(root);
}

/* Ask the server how long is left. Returns true if it answered (the answer
   has then already replaced the sleep plan via on_cmd_message). */
static bool sleep_checkin(int64_t remaining_s)
{
    char msg[112];
    snprintf(msg, sizeof(msg),
             "{\"connected\":true,\"sleeping\":true,\"checkin\":true,\"wake_in\":%lld}",
             (long long)remaining_s);

    for (int attempt = 0; attempt < CHECKIN_ATTEMPTS; attempt++) {
        s_reply_seen = false;
        device_mqtt_publish_status(msg, 0);
        for (int waited = 0; waited < CHECKIN_REPLY_TIMEOUT_MS; waited += 50) {
            if (s_reply_seen) return true;
            vTaskDelay(pdMS_TO_TICKS(50));
        }
    }
    return false;
}

/* Light-sleep until the wake button is pressed or the sleep plan's deadline
   passes. Returns with WiFi and MQTT restarted. */
static void sleep_now(void)
{
    const char *wake = "gpio";

    s_asleep = true;
    color_set_blanked(true);

    while (1) {
        int64_t deadline_us, checkin_us;
        get_sleep_plan(&deadline_us, &checkin_us);
        bool    timed        = deadline_us != 0;
        int64_t remaining_us = deadline_us - esp_timer_get_time();

        if (timed && remaining_us < MIN_SLEEP_S * US_PER_S) {
            wake = "timer";
            break;
        }

        /* Tell the server we are going down (retained, so it survives us). */
        device_mqtt_set_sleeping(true);
        if (device_mqtt_is_connected()) {
            char msg[96];
            if (timed) {
                snprintf(msg, sizeof(msg),
                         "{\"connected\":false,\"sleeping\":true,\"wake_in\":%lld}",
                         (long long)(remaining_us / US_PER_S));
            } else {
                snprintf(msg, sizeof(msg), "{\"connected\":false,\"sleeping\":true}");
            }
            /* Wait for the broker to confirm it: the radio goes off next,
               and a message that is still queued would be lost with it. */
            if (!device_mqtt_publish_status_wait(msg, 1, SLEEP_ANNOUNCE_TIMEOUT_MS)) {
                ESP_LOGW(TAG, "sleep announcement was not acknowledged");
            }
        }

        device_mqtt_suspend();
        wifi_suspend();

        if (timed) {
            int64_t chunk_us = remaining_us < checkin_us ? remaining_us : checkin_us;
            ESP_LOGI(TAG, "light sleep for %lld s of %lld s remaining (GPIO %d wakes)",
                     (long long)(chunk_us / US_PER_S),
                     (long long)(remaining_us / US_PER_S), CONFIG_WAKEUP_GPIO_PIN);
            esp_sleep_enable_timer_wakeup((uint64_t)chunk_us);
        } else {
            ESP_LOGI(TAG, "light sleep until GPIO %d", CONFIG_WAKEUP_GPIO_PIN);
        }

        esp_light_sleep_start();

        esp_sleep_wakeup_cause_t cause = esp_sleep_get_wakeup_cause();
        if (timed) {
            /* Otherwise a later untimed sleep would wake on this stale timer. */
            esp_sleep_disable_wakeup_source(ESP_SLEEP_WAKEUP_TIMER);
        }
        bool by_timer = timed && cause == ESP_SLEEP_WAKEUP_TIMER;
        if (!by_timer) device_mqtt_set_sleeping(false);

        bool up = wifi_resume(WIFI_RESUME_TIMEOUT_MS) == ESP_OK;
        up = device_mqtt_resume(up ? MQTT_RESUME_TIMEOUT_MS : 0) && up;
        ESP_LOGI(TAG, "woke (cause %d), server %s, min free stack %u bytes",
                 (int)cause, up ? "reachable" : "unreachable",
                 (unsigned)uxTaskGetStackHighWaterMark(NULL));

        if (!by_timer) break;   /* button: stay awake */

        if (up) {
            get_sleep_plan(&deadline_us, &checkin_us);
            remaining_us = deadline_us - esp_timer_get_time();
            if (!sleep_checkin(remaining_us > 0 ? remaining_us / US_PER_S : 0)) {
                ESP_LOGW(TAG, "no check-in reply — keeping local wake time");
            }
        }
        /* Loop: re-read the (possibly updated) plan and sleep again or wake. */
    }

    device_mqtt_set_sleeping(false);
    s_sleep_requested = false;
    s_asleep = false;
    color_set_blanked(false);

    if (device_mqtt_is_connected()) {
        char msg[64];
        snprintf(msg, sizeof(msg), "{\"connected\":true,\"wake\":\"%s\"}", wake);
        device_mqtt_publish_status(msg, 1);
    }
    ESP_LOGI(TAG, "awake (%s), min free stack %u bytes", wake,
             (unsigned)uxTaskGetStackHighWaterMark(NULL));
}

static void heartbeat_task(void *arg)
{
    bool crash_reported = false;

    while (1) {
        /* Once the log can reach the server, say why we last crashed. */
        if (!crash_reported && device_mqtt_is_connected()) {
            crash_reported = true;
            crashlog_report();
        }

        /* Read battery status and include in heartbeat */
        BatteryStatus batt = {0};
        cJSON *root = cJSON_CreateObject();

        if (battery_read(&batt) == ESP_OK) {
            cJSON_AddNumberToObject(root, "battery_percent", batt.soc);
            cJSON_AddNumberToObject(root, "battery_mv", batt.voltage_mv);
            if (batt.has_rate) {
                /* %/hr, one decimal place */
                cJSON_AddNumberToObject(root, "battery_rate",
                    (double)lroundf(batt.rate_pct_per_hr * 10.0f) / 10.0);
            }
        }

        cJSON_AddStringToObject(root, "firmware_version", FIRMWARE_VERSION);

        char *json_str = cJSON_PrintUnformatted(root);
        device_mqtt_publish(s_heartbeat_topic, json_str, 1, 0);
        free(json_str);
        cJSON_Delete(root);

        /* Wait out the heartbeat interval in short steps, so a blink or
           sleep request is acted on at once however long the interval is. */
        int64_t next_beat_us = esp_timer_get_time()
            + (int64_t)CONFIG_HEARTBEAT_INTERVAL_SECONDS * 1000000;
        do {
            if (s_blink_requested) {
                s_blink_requested = false;
                ESP_LOGI(TAG, "blinking green for 5 seconds");

                /* Save current color */
                uint8_t saved_r, saved_g, saved_b, saved_w;
                color_get(&saved_r, &saved_g, &saved_b, &saved_w);

                uint32_t blink_end = esp_timer_get_time() / 1000 + 5000;  /* 5 seconds from now */
                while (esp_timer_get_time() / 1000 < blink_end) {
                    color_apply(0, 255, 0, 0, false);  /* Green ON */
                    vTaskDelay(pdMS_TO_TICKS(100));
                    color_apply(0, 0, 0, 0, false);    /* OFF */
                    vTaskDelay(pdMS_TO_TICKS(100));
                }

                /* Restore original color */
                color_apply(saved_r, saved_g, saved_b, saved_w, false);
                ESP_LOGI(TAG, "blink complete, restored color R=%u G=%u B=%u W=%u", saved_r, saved_g, saved_b, saved_w);
            }

            if (s_sleep_requested) {
                s_sleep_requested = false;
                sleep_now();
                break;   /* awake again: say so with a heartbeat straight away */
            }

            vTaskDelay(pdMS_TO_TICKS(REQUEST_POLL_MS));
        } while (esp_timer_get_time() < next_beat_us);
    }
}

void heartbeat_start(void)
{
    char mac[DEVICE_MAC_STR_LEN];
    device_mac_get_str(mac);
    snprintf(s_heartbeat_topic, sizeof(s_heartbeat_topic),
             "devices/%s/heartbeat", mac);
    snprintf(s_cmd_topic, sizeof(s_cmd_topic), "devices/%s/cmd", mac);

    device_mqtt_subscribe(s_cmd_topic, 1, on_cmd_message);
    configure_wakeup_gpio();

    ESP_LOGI(TAG, "heartbeat ready (mac=%s)", mac);
    /* The sleep loop runs here and, on every wake, goes through WiFi/MQTT
       restart, mDNS discovery and the remote-log hook (≈1 kB of locals on its
       own), so give it room. */
    xTaskCreate(heartbeat_task, "heartbeat", 8192, NULL, 5, NULL);
}
