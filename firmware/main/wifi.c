#include "wifi.h"

#include <string.h>
#include "esp_log.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/task.h"

#define WIFI_CONNECTED_BIT BIT0
#define WIFI_FAIL_BIT      BIT1
#define MAX_RETRY          5

static const char *TAG = "wifi";
#define RETRY_DELAY_MIN_MS  1000u
#define RETRY_DELAY_MAX_MS  30000u

static EventGroupHandle_t s_wifi_event_group;
static int s_retry_count = 0;

/* Once the first connection has succeeded we never give up: a dropped link is
   retried forever with backoff, because nobody may be around to reset a node
   that wakes itself up. */
static bool               s_boot_done      = false;
static volatile bool      s_suspended      = false;
static uint32_t           s_retry_delay_ms = RETRY_DELAY_MIN_MS;
static esp_timer_handle_t s_retry_timer    = NULL;

static void retry_timer_cb(void *arg)
{
    if (s_suspended) return;
    if (xEventGroupGetBits(s_wifi_event_group) & WIFI_CONNECTED_BIT) return;
    esp_wifi_connect();
}

static void event_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        if (!s_suspended) esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupClearBits(s_wifi_event_group, WIFI_CONNECTED_BIT);
        if (s_suspended) {
            /* Radio was stopped on purpose for sleep — do not reconnect. */
        } else if (!s_boot_done) {
            if (s_retry_count < MAX_RETRY) {
                esp_wifi_connect();
                s_retry_count++;
                ESP_LOGW(TAG, "retrying connection (%d/%d)", s_retry_count, MAX_RETRY);
            } else {
                xEventGroupSetBits(s_wifi_event_group, WIFI_FAIL_BIT);
            }
        } else {
            ESP_LOGW(TAG, "link lost — reconnecting in %lu ms",
                     (unsigned long)s_retry_delay_ms);
            esp_timer_stop(s_retry_timer);
            esp_timer_start_once(s_retry_timer, (uint64_t)s_retry_delay_ms * 1000u);
            s_retry_delay_ms *= 2;
            if (s_retry_delay_ms > RETRY_DELAY_MAX_MS) {
                s_retry_delay_ms = RETRY_DELAY_MAX_MS;
            }
        }
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *event = (ip_event_got_ip_t *)data;
        ESP_LOGI(TAG, "got IP: " IPSTR, IP2STR(&event->ip_info.ip));
        s_retry_count = 0;
        s_retry_delay_ms = RETRY_DELAY_MIN_MS;
        xEventGroupSetBits(s_wifi_event_group, WIFI_CONNECTED_BIT);
    }
}

esp_err_t wifi_init_sta(void)
{
    s_wifi_event_group = xEventGroupCreate();

    const esp_timer_create_args_t timer_args = {
        .callback = retry_timer_cb,
        .name     = "wifi_retry",
    };
    ESP_ERROR_CHECK(esp_timer_create(&timer_args, &s_retry_timer));

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    esp_event_handler_instance_t instance_any_id;
    esp_event_handler_instance_t instance_got_ip;
    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        WIFI_EVENT, ESP_EVENT_ANY_ID, &event_handler, NULL, &instance_any_id));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        IP_EVENT, IP_EVENT_STA_GOT_IP, &event_handler, NULL, &instance_got_ip));

    wifi_config_t wifi_config = {
        .sta = {
            .ssid     = CONFIG_WIFI_SSID,
            .password = CONFIG_WIFI_PASSWORD,
        },
    };
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi_config));
    ESP_ERROR_CHECK(esp_wifi_start());

    EventBits_t bits = xEventGroupWaitBits(
        s_wifi_event_group,
        WIFI_CONNECTED_BIT | WIFI_FAIL_BIT,
        pdFALSE, pdFALSE,
        portMAX_DELAY);

    if (bits & WIFI_CONNECTED_BIT) {
        ESP_LOGI(TAG, "connected to SSID: %s", CONFIG_WIFI_SSID);
        s_boot_done = true;
        return ESP_OK;
    }

    ESP_LOGE(TAG, "failed to connect to SSID: %s", CONFIG_WIFI_SSID);
    return ESP_FAIL;
}

void wifi_suspend(void)
{
    s_suspended = true;
    esp_timer_stop(s_retry_timer);
    xEventGroupClearBits(s_wifi_event_group, WIFI_CONNECTED_BIT | WIFI_FAIL_BIT);
    esp_wifi_disconnect();
    esp_wifi_stop();
    /* Let the event loop drain the resulting disconnect/stop events while
       s_suspended is still set, so they cannot trigger a reconnect later. */
    vTaskDelay(pdMS_TO_TICKS(100));
}

esp_err_t wifi_resume(uint32_t timeout_ms)
{
    xEventGroupClearBits(s_wifi_event_group, WIFI_CONNECTED_BIT | WIFI_FAIL_BIT);
    s_retry_delay_ms = RETRY_DELAY_MIN_MS;
    s_suspended = false;

    /* STA_START fires from here and kicks off the connection; any failure is
       retried with backoff by the event handler until the link is back. */
    esp_err_t err = esp_wifi_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_wifi_start: %s", esp_err_to_name(err));
        return err;
    }

    EventBits_t bits = xEventGroupWaitBits(
        s_wifi_event_group, WIFI_CONNECTED_BIT,
        pdFALSE, pdFALSE, pdMS_TO_TICKS(timeout_ms));

    if (bits & WIFI_CONNECTED_BIT) return ESP_OK;
    ESP_LOGW(TAG, "no IP after %lu ms — still retrying in background",
             (unsigned long)timeout_ms);
    return ESP_ERR_TIMEOUT;
}
