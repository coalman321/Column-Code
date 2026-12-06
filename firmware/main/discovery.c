#include "discovery.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "sdkconfig.h"
#include "esp_log.h"
#include "mdns.h"
#include "nvs.h"
#include "lwip/ip4_addr.h"

static const char *TAG = "discovery";

#define NVS_NS "discovery"

typedef struct {
    uint32_t ip;          /* network byte order, IPv4 */
    uint16_t mqtt_port;
    uint16_t http_port;
} found_t;

esp_err_t discovery_init(void)
{
    esp_err_t err = mdns_init();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "mdns_init failed: %s", esp_err_to_name(err));
    }
    return err;
}

/* Query one service type; returns true and fills ip/port on success. */
static bool query_service(const char *service, uint32_t *ip, uint16_t *port)
{
    mdns_result_t *res = NULL;
    esp_err_t err = mdns_query_ptr(service, "_tcp", CONFIG_DISCOVERY_TIMEOUT_MS, 4, &res);
    if (err != ESP_OK || !res) {
        return false;
    }

    bool ok = false;
    for (mdns_result_t *r = res; r && !ok; r = r->next) {
        for (mdns_ip_addr_t *a = r->addr; a; a = a->next) {
            if (a->addr.type == ESP_IPADDR_TYPE_V4) {
                *ip   = a->addr.u_addr.ip4.addr;
                *port = r->port;
                ok    = true;
                break;
            }
        }
    }
    mdns_query_results_free(res);
    return ok;
}

static void save_cache(const found_t *f)
{
    nvs_handle_t h;
    if (nvs_open(NVS_NS, NVS_READWRITE, &h) != ESP_OK) return;
    nvs_set_u32(h, "ip", f->ip);
    nvs_set_u16(h, "mqtt_port", f->mqtt_port);
    nvs_set_u16(h, "http_port", f->http_port);
    nvs_commit(h);
    nvs_close(h);
}

static bool load_cache(found_t *f)
{
    nvs_handle_t h;
    if (nvs_open(NVS_NS, NVS_READONLY, &h) != ESP_OK) return false;
    bool ok = nvs_get_u32(h, "ip", &f->ip) == ESP_OK &&
              nvs_get_u16(h, "mqtt_port", &f->mqtt_port) == ESP_OK &&
              nvs_get_u16(h, "http_port", &f->http_port) == ESP_OK;
    nvs_close(h);
    return ok;
}

static void format_urls(const found_t *f, char *mqtt_url, size_t mqtt_len,
                        char *http_url, size_t http_len)
{
    esp_ip4_addr_t a = { .addr = f->ip };
    snprintf(mqtt_url, mqtt_len, "mqtt://" IPSTR ":%u", IP2STR(&a), f->mqtt_port);
    snprintf(http_url, http_len, "http://" IPSTR ":%u", IP2STR(&a), f->http_port);
}

esp_err_t discovery_resolve(char *mqtt_url, size_t mqtt_len,
                            char *http_url, size_t http_len)
{
    found_t f = {0};

#if CONFIG_DISCOVERY_ENABLE
    for (int attempt = 0; attempt < 3; attempt++) {
        uint32_t mip = 0, hip = 0;
        uint16_t mport = 0, hport = 0;
        bool m = query_service("_mqtt", &mip, &mport);
        /* The HTTP service is optional: if absent, assume it lives on the
           broker host at the fallback port from Kconfig. */
        bool h = query_service("_http", &hip, &hport);

        if (m) {
            f.ip        = mip;
            f.mqtt_port = mport;
            f.http_port = (h && hip == mip) ? hport : 0;
            if (f.http_port == 0) {
                /* Derive from fallback URL's port. */
                const char *colon = strrchr(CONFIG_SERVER_BASE_URL, ':');
                f.http_port = colon ? (uint16_t)atoi(colon + 1) : 8000;
            }
            save_cache(&f);
            format_urls(&f, mqtt_url, mqtt_len, http_url, http_len);
            ESP_LOGI(TAG, "discovered server: %s / %s", mqtt_url, http_url);
            return ESP_OK;
        }
        ESP_LOGW(TAG, "mDNS lookup attempt %d failed", attempt + 1);
    }

    if (load_cache(&f)) {
        format_urls(&f, mqtt_url, mqtt_len, http_url, http_len);
        ESP_LOGW(TAG, "using cached server: %s / %s", mqtt_url, http_url);
        return ESP_OK;
    }
#endif

    snprintf(mqtt_url, mqtt_len, "%s", CONFIG_MQTT_BROKER_URL);
    snprintf(http_url, http_len, "%s", CONFIG_SERVER_BASE_URL);
    ESP_LOGW(TAG, "discovery failed, using configured fallback: %s", mqtt_url);
    return ESP_ERR_NOT_FOUND;
}
