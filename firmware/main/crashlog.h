#pragma once

/* Keeps a short record of the last panic in RTC memory (which survives the
   reboot) so it can be read back without a serial cable. */

/* Log the record of the previous panic, if there is one, then clear it.
   Call once MQTT is connected so the lines reach the server's log. */
void crashlog_report(void);
