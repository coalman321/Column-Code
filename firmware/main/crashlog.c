#include "crashlog.h"

#include <string.h>
#include <stdint.h>
#include "esp_attr.h"
#include "esp_log.h"
#include "esp_private/panic_internal.h"
#include "riscv/rvruntime-frames.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "soc/soc.h"

static const char *TAG = "crashlog";

#define CRASH_MAGIC   0xC0DEDEADu
#define STACK_ADDRS   20
#define STACK_SCAN    192   /* words of stack searched for return addresses */

typedef struct {
    uint32_t magic;
    char     reason[64];
    char     task[16];
    uint32_t pc, ra, sp, mcause, mtval;
    uint32_t addrs[STACK_ADDRS];   /* code addresses found on the stack */
} crash_t;

static RTC_NOINIT_ATTR crash_t s_crash;

static inline bool is_code(uint32_t a)
{
    return (a >= SOC_IROM_LOW && a < SOC_IROM_HIGH) ||
           (a >= SOC_IRAM_LOW && a < SOC_IRAM_HIGH);
}

static inline bool is_ram(uint32_t a)
{
    return a >= SOC_DRAM_LOW && a < SOC_DRAM_HIGH - 4;
}

void __real_esp_panic_handler(panic_info_t *info);

/* Linked in place of esp_panic_handler (see CMakeLists.txt). Runs in the
   panic context: no logging, no allocation, no locks. */
void __wrap_esp_panic_handler(panic_info_t *info)
{
    memset(&s_crash, 0, sizeof(s_crash));
    if (info->reason) {
        strlcpy(s_crash.reason, info->reason, sizeof(s_crash.reason));
    }
    TaskHandle_t t = xTaskGetCurrentTaskHandle();
    if (t) strlcpy(s_crash.task, pcTaskGetName(t), sizeof(s_crash.task));

    const RvExcFrame *f = info->frame;
    if (f) {
        s_crash.pc     = (uint32_t)(info->addr ? info->addr : (void *)f->mepc);
        s_crash.ra     = (uint32_t)f->ra;
        s_crash.sp     = (uint32_t)f->sp;
        s_crash.mcause = (uint32_t)f->mcause;
        s_crash.mtval  = (uint32_t)f->mtval;

        int n = 0;
        uint32_t sp = s_crash.sp & ~3u;
        for (int i = 0; i < STACK_SCAN && n < STACK_ADDRS; i++) {
            uint32_t p = sp + (uint32_t)i * 4;
            if (!is_ram(p)) break;
            uint32_t v = *(const uint32_t *)p;
            if (is_code(v)) s_crash.addrs[n++] = v;
        }
    }
    s_crash.magic = CRASH_MAGIC;

    __real_esp_panic_handler(info);
}

void crashlog_report(void)
{
    if (s_crash.magic != CRASH_MAGIC) return;
    s_crash.reason[sizeof(s_crash.reason) - 1] = '\0';
    s_crash.task[sizeof(s_crash.task) - 1] = '\0';

    ESP_LOGE(TAG, "last panic: '%s' in task '%s'", s_crash.reason, s_crash.task);
    ESP_LOGE(TAG, "pc=0x%08lx ra=0x%08lx sp=0x%08lx mcause=0x%lx mtval=0x%08lx",
             (unsigned long)s_crash.pc, (unsigned long)s_crash.ra,
             (unsigned long)s_crash.sp, (unsigned long)s_crash.mcause,
             (unsigned long)s_crash.mtval);
    for (int i = 0; i < STACK_ADDRS; i += 5) {
        if (!s_crash.addrs[i]) break;
        ESP_LOGE(TAG, "stack: 0x%08lx 0x%08lx 0x%08lx 0x%08lx 0x%08lx",
                 (unsigned long)s_crash.addrs[i],     (unsigned long)s_crash.addrs[i + 1],
                 (unsigned long)s_crash.addrs[i + 2], (unsigned long)s_crash.addrs[i + 3],
                 (unsigned long)s_crash.addrs[i + 4]);
    }
    s_crash.magic = 0;
}
