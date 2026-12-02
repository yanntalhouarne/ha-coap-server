/*
 * Yann T.
 *
 * mcumgr_poll.c
 *
 * Polls the Thread parent faster while mcumgr is in use, or the 'log' resource is read. A
 * sleepy device only receives a message when it polls, so at the normal poll period each
 * request of an image upload would wait for up to a full period. On USB power, the normal
 * period is at most CONFIG_HACOAP_USB_POLL_PERIOD_MS.
 */

#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>
#include <zephyr/mgmt/mcumgr/mgmt/callbacks.h>
#include <zephyr/mgmt/mcumgr/mgmt/mgmt.h>
#include <zephyr/net/openthread.h>
#include <openthread/link.h>

#include "diag.h"
#include "mcumgr_poll.h"

LOG_MODULE_DECLARE(coap_server, CONFIG_COAP_SERVER_LOG_LEVEL);

BUILD_ASSERT(CONFIG_HACOAP_MCUMGR_POLL_PERIOD_MS < CONFIG_OPENTHREAD_POLL_PERIOD,
	     "The mcumgr poll period must be shorter than the normal one");

/* Only used from the system work queue */
static bool fast_polling;

/* The poll period when not polling fast (the 'poll_ms' setting) */
static atomic_t normal_period_ms = ATOMIC_INIT(CONFIG_OPENTHREAD_POLL_PERIOD);

/* On USB power (power.c) */
static atomic_t usb_powered = ATOMIC_INIT(0);

/* The poll period when not polling fast: the setting, or shorter on USB power */
static uint32_t normal_period(void)
{
	uint32_t period_ms = (uint32_t)atomic_get(&normal_period_ms);

	if (atomic_get(&usb_powered) && (period_ms > CONFIG_HACOAP_USB_POLL_PERIOD_MS))
	{
		period_ms = CONFIG_HACOAP_USB_POLL_PERIOD_MS;
	}
	return period_ms;
}

static void set_poll_period(uint32_t period_ms)
{
	struct openthread_context *context = openthread_get_default_context();
	otError error;

	openthread_api_mutex_lock(context);
	error = otLinkSetPollPeriod(context->instance, period_ms);
	openthread_api_mutex_unlock(context);

	if (error != OT_ERROR_NONE)
	{
		LOG_ERR("Could not set the poll period to %u ms (error: %d)", period_ms, error);
	}
}

static void on_fast_poll_work(struct k_work *work)
{
	ARG_UNUSED(work);

	if (!fast_polling)
	{
		fast_polling = true;
		set_poll_period(CONFIG_HACOAP_MCUMGR_POLL_PERIOD_MS);
		LOG_INF("mcumgr or log reader: poll period %d ms", CONFIG_HACOAP_MCUMGR_POLL_PERIOD_MS);
	}
}

static void on_normal_poll_work(struct k_work *work)
{
	ARG_UNUSED(work);

	fast_polling = false;
	set_poll_period(normal_period());
	LOG_INF("mcumgr and log idle: poll period %u ms", normal_period());
}

static void on_apply_work(struct k_work *work)
{
	ARG_UNUSED(work);

	if (!fast_polling)
	{
		set_poll_period(normal_period());
	}
}

DIAG_TRACKED_WORK(on_fast_poll_work_tracked, on_fast_poll_work, "fast_poll")
static K_WORK_DEFINE(fast_poll_work, on_fast_poll_work_tracked);
DIAG_TRACKED_WORK(on_normal_poll_work_tracked, on_normal_poll_work, "normal_poll")
static K_WORK_DELAYABLE_DEFINE(normal_poll_work, on_normal_poll_work_tracked);
DIAG_TRACKED_WORK(on_apply_work_tracked, on_apply_work, "poll_apply")
static K_WORK_DEFINE(apply_work, on_apply_work_tracked);

void mcumgr_poll_set_normal_period(uint32_t period_ms)
{
	atomic_set(&normal_period_ms, (long)period_ms);
	k_work_submit(&apply_work);
}

void mcumgr_poll_set_usb_power(bool powered)
{
	atomic_set(&usb_powered, powered ? 1 : 0);
	k_work_submit(&apply_work);
}

void mcumgr_poll_hold(void)
{
	k_work_submit(&fast_poll_work);
	k_work_reschedule(&normal_poll_work, K_SECONDS(CONFIG_HACOAP_MCUMGR_POLL_TIMEOUT_S));
}

/* Called for every mcumgr request (USB or UDP), from the mcumgr thread */
static int32_t on_mcumgr_request(uint32_t event, int32_t rc, bool *abort_more, void *data,
				 size_t data_size)
{
	ARG_UNUSED(event);
	ARG_UNUSED(rc);
	ARG_UNUSED(abort_more);
	ARG_UNUSED(data);
	ARG_UNUSED(data_size);

	mcumgr_poll_hold();

	return MGMT_ERR_EOK;
}

static struct mgmt_callback mcumgr_request_cb = {
	.callback = on_mcumgr_request,
	.event_id = MGMT_EVT_OP_CMD_RECV,
};

void mcumgr_poll_init(void)
{
	mgmt_callback_register(&mcumgr_request_cb);
}
