/*
 * Yann T.
 *
 * diag.h
 *
 * Why the device last restarted, a record of the last crash, the number of boots, and its
 * link to its parent: the 'diag' CoAP resource, which the fleet manager reads at each refresh.
 */

#ifndef DIAG_H_
#define DIAG_H_

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <openthread/instance.h>

enum diag_reset
{
	DIAG_RESET_POWER,    // power-on or brownout (also: no reason recorded)
	DIAG_RESET_PIN,      // the reset pin
	DIAG_RESET_SOFT,     // a software reset: after an update, or an mcumgr reset
	DIAG_RESET_WATCHDOG, // the watchdog: the system work queue stalled
	DIAG_RESET_LOCKUP,   // a CPU lockup
	DIAG_RESET_CRASH,    // a fatal error (see the crash record)
	DIAG_RESET_OTHER,
};

/* The device's link to its parent, read from OpenThread */
struct diag_link
{
	const char *role;       // "disabled", "detached", "child", "router" or "leader"
	bool attached;
	uint16_t rloc16;        // the device's own short address
	uint16_t parent_rloc16;
	int8_t parent_rssi;     // average (dBm)
	int8_t last_rssi;       // last frame (dBm)
	uint8_t link_quality;   // 0 to 3, incoming
	uint8_t link_quality_out; // 0 to 3, how the parent heard it (the margin in its Parent Response, when it attached)
	/* Its radio since boot (OpenThread's MAC and MLE counters), read attached or not: why it
	 * leaves its parent. A link that's weak loses frames for want of an acknowledgement
	 * (tx_fail, retry); a busy channel (Wi-Fi, interference) fails the clear channel check (cca) */
	uint32_t tx;            // frames sent that asked for an acknowledgement (data polls included)
	uint32_t retry;         // retransmissions
	uint32_t tx_fail;       // frames given up on after every retry (no acknowledgement)
	uint32_t cca;           // frames not sent: the channel was busy
	uint16_t attach;        // attach attempts while detached
};

/* What the system work queue was running when the watchdog fired: each of its handlers is
 * wrapped (DIAG_TRACKED_WORK) to say so, and the watchdog's interrupt, just before it resets the
 * SoC, writes it to RAM that the next boot reads (with the thread the CPU was running: "idle"
 * when a handler was waiting for something, another thread when it kept the CPU). */
void diag_work_enter(const char *name);
void diag_work_leave(void);
void diag_watchdog_timeout(void);

/* static void wrapper(struct k_work *): runs 'handler', noted as 'name' (11 characters at most) */
#ifndef HACOAP_UNIT_TEST
#define DIAG_TRACKED_WORK(wrapper, handler, name)                                                  \
	static void wrapper(struct k_work *work)                                                   \
	{                                                                                          \
		diag_work_enter(name);                                                             \
		handler(work);                                                                     \
		diag_work_leave();                                                                 \
	}
#else /* the modules' own unit tests: diag.c isn't there */
#define DIAG_TRACKED_WORK(wrapper, handler, name)                                                  \
	static void wrapper(struct k_work *work)                                                   \
	{                                                                                          \
		handler(work);                                                                     \
	}
#endif

/* Reads and clears the reset cause and the crash record, and counts the boot. Call once at
 * boot, after device_settings_init() (the count is stored with the settings). */
void diag_init(void);

enum diag_reset diag_reset_cause(void);
const char *diag_reset_name(enum diag_reset cause);

/* Reads the link to the parent. Call from the OpenThread thread (a CoAP handler). */
void diag_link_read(otInstance *instance, struct diag_link *link);

/* Writes the 'diag' payload, for example
 * "boots=12,up=3600,reset=crash,fault=3@0001a2b4,role=child,srp=registered,rloc=5c01,parent=5c00,rssi=-62,
 *  last_rssi=-60,lq=3,lq_out=3,soil_mv=1696,power=charging,button_s=6,pump_ms=14020,pump_s=3,observers=3,
 *  vbat=3712,failed=0,tx=5210,retry=96,tx_fail=4,cca=0,attach=1"
 * ('fault' only after a crash, 'wdt' (<handler>/<thread>, see diag_watchdog_timeout) only after
 * the watchdog with its record, the link only when attached; 'srp' is srp_state(), 'power'
 * power_name(), 'button_s' pump_button_seconds(), 'pump_ms' pump_run_ms(), 'pump_s' the pump's run
 * time setting, 'observers' how many can observe 'hist' at once, with CONFIG_HACOAP_PUSH; 'vbat' the
 * battery's voltage in mV, -1 when the fuel gauge didn't give it, 'failed' the SENSOR_* bits
 * (sensors.h) of the sensors the last sample couldn't read: last, so that a full buffer drops them
 * first; then 'parents', how many times it changed parents since boot, with 'parent_why' (better or
 * lost) for the last change, 'forgot' (button@<boot> or app@<boot>) once it forgot its network, and
 * the radio's counters since boot: tx, retry, tx_fail, cca, attach (see struct diag_link)).
 * Returns its length. */
/* Notes a change of its Thread state (OpenThread's state callback, its lock held): counts the
 * times it changed parents since boot, and whether the last one came after losing the one before
 * (detached in between) or found a better one (parent search, without detaching). */
void diag_thread_changed(otInstance *instance);

size_t diag_format(char *payload, size_t size, const struct diag_link *link, const char *srp, int32_t soil_mv,
		   const char *power, uint32_t button_s, uint32_t pump_ms, uint8_t pump_s, int32_t battery_mv,
		   uint32_t failed);

#endif // DIAG_H_
