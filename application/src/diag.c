/*
 * Yann T.
 *
 * diag.c
 *
 * Restart and crash records, and the 'diag' payload (see diag.h).
 *
 * The crash record is written by the fatal error handler (which replaces the SDK's,
 * CONFIG_RESET_ON_FATAL_ERROR=n) into RAM that is not cleared at boot, then the device
 * resets: the next boot finds it there. RAM keeps its content through a software reset, so
 * the record survives; a power loss clears it, and a magic value and a check word tell.
 *
 * The watchdog's record works the same way, written in the watchdog's interrupt just before its
 * reset: the handler the system work queue was running (each one says, DIAG_TRACKED_WORK) and the
 * thread the CPU was in. Whether the nRF52840's RAM keeps it through a watchdog reset and the
 * bootloader isn't certain: without it (the check word fails), 'diag' says watchdog as before.
 */

#include <zephyr/drivers/hwinfo.h>
#include <zephyr/fatal.h>
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>
#include <zephyr/logging/log_ctrl.h>
#include <zephyr/sys/reboot.h>
#include <openthread/link.h>
#include <openthread/thread.h>
#include <stdio.h>
#include <string.h>

#include "device_settings.h"
#include "diag.h"

LOG_MODULE_DECLARE(coap_server, CONFIG_COAP_SERVER_LOG_LEVEL);

#define CRASH_MAGIC 0x48434352U // "HCCR"

struct crash_record
{
	uint32_t magic;
	uint32_t reason; // K_ERR_* (zephyr/fatal_types.h)
	uint32_t pc;     // where it happened
	uint32_t check;  // magic ^ reason ^ pc
};

static __noinit struct crash_record crash; // written just before a reset, read at the next boot

static enum diag_reset reset_cause;
static bool crashed;
static struct crash_record last_crash;

/* The watchdog's record: what the system work queue ran when it fired (diag_watchdog_timeout).
 * Written in its interrupt, about 60 µs before the reset, read like the crash record. */
#define WDT_MAGIC 0x48435744U // "HCWD"
#define WDT_NAME_SIZE 12U

struct watchdog_record
{
	uint32_t magic;
	char work[WDT_NAME_SIZE];   // the handler running ("" between two)
	char thread[WDT_NAME_SIZE]; // the thread the CPU ran ("" without thread names)
	uint32_t check;             // watchdog_check()
};

static __noinit struct watchdog_record wdt_record;
static bool wdt_caught;
static struct watchdog_record last_wdt;
static const char *volatile work_running; // the system work queue's handler now, or NULL

/* Its parents since boot (diag_thread_changed) */
static uint16_t parent_rloc16 = 0xFFFFU; // the one it has, 0xFFFF: none yet
static bool detached_since;              // it lost its parent since it last had one
static uint32_t parent_changes;
static bool last_change_lost;

static const char *const reset_names[] = {
	[DIAG_RESET_POWER] = "power",
	[DIAG_RESET_PIN] = "pin",
	[DIAG_RESET_SOFT] = "soft",
	[DIAG_RESET_WATCHDOG] = "watchdog",
	[DIAG_RESET_LOCKUP] = "lockup",
	[DIAG_RESET_CRASH] = "crash",
	[DIAG_RESET_OTHER] = "other",
};

static const char *const role_names[] = {"disabled", "detached", "child", "router", "leader"};

void k_sys_fatal_error_handler(unsigned int reason, const z_arch_esf_t *esf)
{
	crash.magic = CRASH_MAGIC;
	crash.reason = reason;
	crash.pc = (esf != NULL) ? esf->basic.pc : 0U;
	crash.check = crash.magic ^ crash.reason ^ crash.pc;

	LOG_PANIC();
	LOG_ERR("Fatal error %u at 0x%08x: resetting", reason, (unsigned int)crash.pc);
	sys_reboot(SYS_REBOOT_COLD);
}

static uint32_t watchdog_check(const struct watchdog_record *record)
{
	uint32_t check = record->magic;

	for (size_t i = 0U; i < WDT_NAME_SIZE; i++)
	{
		check = (check * 31U) + (uint8_t)record->work[i];
		check = (check * 31U) + (uint8_t)record->thread[i];
	}
	return check;
}

/* A name as one 'diag' value: no separators, cut to fit */
static void copy_name(char *to, const char *from)
{
	size_t i = 0U;

	for (; (from != NULL) && (from[i] != '\0') && (i < WDT_NAME_SIZE - 1U); i++)
	{
		to[i] = ((from[i] == ',') || (from[i] == '=') || (from[i] == '/') || (from[i] == ' ')) ? '_' : from[i];
	}
	to[i] = '\0';
}

void diag_work_enter(const char *name)
{
	work_running = name;
}

void diag_work_leave(void)
{
	work_running = NULL;
}

void diag_watchdog_timeout(void)
{
	memset(&wdt_record, 0, sizeof(wdt_record));
	copy_name(wdt_record.work, work_running);
	copy_name(wdt_record.thread, k_thread_name_get(k_current_get()));
	wdt_record.magic = WDT_MAGIC;
	wdt_record.check = watchdog_check(&wdt_record);
}

/* The most telling cause among the hardware's reset reasons */
static enum diag_reset cause_from_hwinfo(uint32_t flags)
{
	if (flags & RESET_WATCHDOG)
	{
		return DIAG_RESET_WATCHDOG;
	}
	if (flags & RESET_CPU_LOCKUP)
	{
		return DIAG_RESET_LOCKUP;
	}
	if (flags & RESET_SOFTWARE)
	{
		return DIAG_RESET_SOFT;
	}
	if (flags & RESET_PIN)
	{
		return DIAG_RESET_PIN;
	}
	if ((flags == 0U) || (flags & (RESET_POR | RESET_BROWNOUT)))
	{
		return DIAG_RESET_POWER;
	}
	return DIAG_RESET_OTHER;
}

void diag_init(void)
{
	uint32_t flags = 0U;
	int err;

	if (hwinfo_get_reset_cause(&flags) != 0)
	{
		flags = 0U;
	}
	(void)hwinfo_clear_reset_cause(); // the reasons add up until cleared

	crashed = (crash.magic == CRASH_MAGIC) && (crash.check == (crash.magic ^ crash.reason ^ crash.pc));
	if (crashed)
	{
		last_crash = crash;
	}
	memset(&crash, 0, sizeof(crash));

	reset_cause = crashed ? DIAG_RESET_CRASH : cause_from_hwinfo(flags);

	/* Only after the watchdog: a record left from an earlier one, kept through other resets,
	 * isn't this one's */
	wdt_caught = (reset_cause == DIAG_RESET_WATCHDOG) && (wdt_record.magic == WDT_MAGIC) &&
		     (wdt_record.check == watchdog_check(&wdt_record));
	if (wdt_caught)
	{
		last_wdt = wdt_record;
		last_wdt.work[WDT_NAME_SIZE - 1U] = '\0';
		last_wdt.thread[WDT_NAME_SIZE - 1U] = '\0';
	}
	memset(&wdt_record, 0, sizeof(wdt_record));

	err = device_settings_count_boot();
	if (err != 0)
	{
		LOG_ERR("Could not store the boot count (%d)", err);
	}

	if (crashed)
	{
		LOG_WRN("Boot %u, after a crash: fatal error %u at 0x%08x", device_settings_boots(),
			last_crash.reason, (unsigned int)last_crash.pc);
	}
	else if (wdt_caught)
	{
		LOG_WRN("Boot %u, after the watchdog: running %s, the CPU in %s", device_settings_boots(),
			(last_wdt.work[0] != '\0') ? last_wdt.work : "no handler",
			(last_wdt.thread[0] != '\0') ? last_wdt.thread : "?");
	}
	else
	{
		LOG_INF("Boot %u, reset cause: %s (0x%x)", device_settings_boots(), reset_names[reset_cause],
			(unsigned int)flags);
	}
}

enum diag_reset diag_reset_cause(void)
{
	return reset_cause;
}

const char *diag_reset_name(enum diag_reset cause)
{
	return ((unsigned int)cause < ARRAY_SIZE(reset_names)) ? reset_names[cause] : "other";
}

void diag_link_read(otInstance *instance, struct diag_link *link)
{
	otDeviceRole role = otThreadGetDeviceRole(instance);
	otRouterInfo parent;

	const otMacCounters *mac = otLinkGetCounters(instance);
	const otMleCounters *mle = otThreadGetMleCounters(instance);

	memset(link, 0, sizeof(*link));
	link->role = ((unsigned int)role < ARRAY_SIZE(role_names)) ? role_names[role] : "unknown";
	if (mac != NULL)
	{
		link->tx = mac->mTxAckRequested;
		link->retry = mac->mTxRetry;
		link->tx_fail = mac->mTxDirectMaxRetryExpiry + mac->mTxIndirectMaxRetryExpiry;
		link->cca = mac->mTxErrCca + mac->mTxErrBusyChannel;
	}
	if (mle != NULL)
	{
		link->attach = mle->mAttachAttempts;
	}
	link->attached = (role == OT_DEVICE_ROLE_CHILD) || (role == OT_DEVICE_ROLE_ROUTER) ||
			 (role == OT_DEVICE_ROLE_LEADER);
	if (!link->attached)
	{
		return;
	}

	link->rloc16 = otThreadGetRloc16(instance);
	if (otThreadGetParentInfo(instance, &parent) == OT_ERROR_NONE)
	{
		link->parent_rloc16 = parent.mRloc16;
		link->link_quality = parent.mLinkQualityIn;
		link->link_quality_out = parent.mLinkQualityOut;
	}
	(void)otThreadGetParentAverageRssi(instance, &link->parent_rssi);
	(void)otThreadGetParentLastRssi(instance, &link->last_rssi);
}

void diag_thread_changed(otInstance *instance)
{
	otDeviceRole role = otThreadGetDeviceRole(instance);
	otRouterInfo parent;

	if ((role == OT_DEVICE_ROLE_DETACHED) || (role == OT_DEVICE_ROLE_DISABLED))
	{
		detached_since = detached_since || (parent_rloc16 != 0xFFFFU);
		return;
	}
	if ((role != OT_DEVICE_ROLE_CHILD) || (otThreadGetParentInfo(instance, &parent) != OT_ERROR_NONE))
	{
		return; // a router has no parent
	}
	if ((parent_rloc16 != 0xFFFFU) && (parent.mRloc16 != parent_rloc16))
	{
		parent_changes++;
		last_change_lost = detached_since;
	}
	parent_rloc16 = parent.mRloc16;
	detached_since = false;
}

size_t diag_format(char *payload, size_t size, const struct diag_link *link, const char *srp, int32_t soil_mv,
		   const char *power, uint32_t button_s, uint32_t pump_ms, uint8_t pump_s, int32_t battery_mv,
		   uint32_t failed)
{
	size_t length = 0U;
	int written;

#define APPEND(...)                                                                           \
	do                                                                                    \
	{                                                                                     \
		written = snprintf(&payload[length], size - length, __VA_ARGS__);             \
		if ((written < 0) || ((size_t)written >= size - length))                      \
		{                                                                             \
			return length;                                                        \
		}                                                                             \
		length += (size_t)written;                                                    \
	} while (0)

	if (size == 0U)
	{
		return 0U;
	}
	payload[0] = '\0';

	APPEND("boots=%u,up=%u,reset=%s", (unsigned int)device_settings_boots(),
	       (unsigned int)(k_uptime_get() / MSEC_PER_SEC), diag_reset_name(reset_cause));
	if (crashed)
	{
		APPEND(",fault=%u@%08x", (unsigned int)last_crash.reason, (unsigned int)last_crash.pc);
	}
	if (wdt_caught)
	{
		APPEND(",wdt=%s/%s", (last_wdt.work[0] != '\0') ? last_wdt.work : "-",
		       (last_wdt.thread[0] != '\0') ? last_wdt.thread : "-");
	}
	APPEND(",role=%s,srp=%s", link->role, srp);
	if (link->attached)
	{
		APPEND(",rloc=%04x,parent=%04x,rssi=%d,last_rssi=%d,lq=%u,lq_out=%u", link->rloc16, link->parent_rloc16,
		       link->parent_rssi, link->last_rssi, link->link_quality, link->link_quality_out);
	}
	APPEND(",soil_mv=%d", (int)soil_mv);
	APPEND(",power=%s", power);
	APPEND(",button_s=%u", (unsigned int)button_s);
	APPEND(",pump_ms=%u", (unsigned int)pump_ms);
	APPEND(",pump_s=%u", (unsigned int)pump_s);
#ifdef CONFIG_HACOAP_PUSH
	/* How many can observe 'hist' at once: Home Assistant only registers beside the fleet manager
	 * when there's room for both (firmware without this field keeps one) */
	APPEND(",observers=%u", (unsigned int)CONFIG_HACOAP_PUSH_OBSERVERS);
#endif
	APPEND(",vbat=%d", (int)battery_mv);
	APPEND(",failed=%u", (unsigned int)failed);
	APPEND(",parents=%u", (unsigned int)parent_changes);
	if (parent_changes > 0U)
	{
		APPEND(",parent_why=%s", last_change_lost ? "lost" : "better");
	}
	{
		struct device_forgot_record forgot = device_settings_forgot();

		if ((forgot.reason == FORGOT_BUTTON) || (forgot.reason == FORGOT_REQUEST))
		{
			APPEND(",forgot=%s@%u", (forgot.reason == FORGOT_BUTTON) ? "button" : "app", (unsigned int)forgot.boot);
		}
	}
	APPEND(",tx=%u,retry=%u,tx_fail=%u,cca=%u,attach=%u", (unsigned int)link->tx, (unsigned int)link->retry,
	       (unsigned int)link->tx_fail, (unsigned int)link->cca, (unsigned int)link->attach);

#undef APPEND

	return length;
}
