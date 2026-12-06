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

static const char *s_source = "none";

const char *discovery_last_source(void)
{
    return s_source;
}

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

/* Look up one service of the server's own instance (e.g. "column._mqtt._tcp").
   Asking for the named instance, rather than browsing the service type, means
   another broker or web server on the LAN can never be picked by mistake, and
   the query returns as soon as the answer arrives instead of waiting out the
   timeout to collect more results. Returns true and fills port; *ip is filled
   if the answer carried an IPv4 address, else left at 0. */
static bool query_service(const char *service, uint32_t *ip, uint16_t *port,
                          char *host, size_t host_len)
{
    mdns_result_t *res = NULL;
    esp_err_t err = mdns_query_srv(CONFIG_DISCOVERY_INSTANCE, service, "_tcp",
                                   CONFIG_DISCOVERY_TIMEOUT_MS, &res);
    if (err != ESP_OK || !res) {
        return false;
    }

    *port = res->port;
    *ip   = 0;
    if (host && host_len) {
        strlcpy(host, res->hostname ? res->hostname : "", host_len);
    }
    for (mdns_ip_addr_t *a = res->addr; a; a = a->next) {
        if (a->addr.type == ESP_IPADDR_TYPE_V4) {
            *ip = a->addr.u_addr.ip4.addr;
            break;
        }
    }
    mdns_query_results_free(res);
    return *port != 0;
}

/* Find the server: its address, MQTT port and (optionally) HTTP port. */
static bool find_server(found_t *f)
{
    char host[64] = "";
    uint32_t ip = 0;
    uint16_t mport = 0;

    if (!query_service("_mqtt", &ip, &mport, host, sizeof(host))) {
        return false;
    }
    if (ip == 0) {
        /* The SRV answer names the host; its address may come separately. */
        esp_ip4_addr_t addr = { 0 };
        if (host[0] == '\0' ||
            mdns_query_a(host, CONFIG_DISCOVERY_TIMEOUT_MS, &addr) != ESP_OK) {
            return false;
        }
        ip = addr.addr;
    }
    if (ip == 0) return false;

    /* The HTTP service is optional: if the server does not advertise it,
       assume it is on the fallback port from Kconfig. */
    uint32_t hip = 0;
    uint16_t hport = 0;
    if (!query_service("_http", &hip, &hport, NULL, 0)) {
        const char *colon = strrchr(CONFIG_SERVER_BASE_URL, ':');
        hport = colon ? (uint16_t)atoi(colon + 1) : 8000;
    }

    f->ip        = ip;
    f->mqtt_port = mport;
    f->http_port = hport;
    return true;
}

static bool load_cache(found_t *f);

static void save_cache(const found_t *f)
{
    /* Discovery runs on every wake; only touch flash when something changed. */
    found_t old;
    if (load_cache(&old) && old.ip == f->ip &&
        old.mqtt_port == f->mqtt_port && old.http_port == f->http_port) {
        return;
    }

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
        if (find_server(&f)) {
            save_cache(&f);
            format_urls(&f, mqtt_url, mqtt_len, http_url, http_len);
            ESP_LOGI(TAG, "discovered server: %s / %s", mqtt_url, http_url);
            s_source = "mdns";
            return ESP_OK;
        }
        ESP_LOGW(TAG, "mDNS lookup attempt %d failed", attempt + 1);
    }

    if (load_cache(&f)) {
        format_urls(&f, mqtt_url, mqtt_len, http_url, http_len);
        ESP_LOGW(TAG, "using cached server: %s / %s", mqtt_url, http_url);
        s_source = "cache";
        return ESP_OK;
    }
#endif

    snprintf(mqtt_url, mqtt_len, "%s", CONFIG_MQTT_BROKER_URL);
    snprintf(http_url, http_len, "%s", CONFIG_SERVER_BASE_URL);
    s_source = "fallback";
    ESP_LOGW(TAG, "discovery failed, using configured fallback: %s", mqtt_url);
    return ESP_ERR_NOT_FOUND;
}
