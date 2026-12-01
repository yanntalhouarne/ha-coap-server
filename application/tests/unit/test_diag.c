/*
 * test_diag.c
 *
 * Restart and crash records, the link to the parent, and the 'diag' payload (src/diag.c).
 */

#include "test.h"

#include "../../src/diag.c"

/* ---------------------------------------------------------------- fake settings */

static uint32_t fake_boots;
static int fake_boot_counts;

uint32_t device_settings_boots(void)
{
	return fake_boots;
}

static struct device_forgot_record fake_forgot;

struct device_forgot_record device_settings_forgot(void)
{
	return fake_forgot;
}

int device_settings_count_boot(void)
{
	fake_boots++;
	fake_boot_counts++;
	return 0;
}

/* ---------------------------------------------------------------- helpers */

static char payload[256];

static void reset_module(void)
{
	fake_boots = 11;
	fake_boot_counts = 0;
	memset(&crash, 0, sizeof(crash));
	crashed = false;
	fake_forgot = (struct device_forgot_record){0};
	parent_rloc16 = 0xFFFFU;
	detached_since = false;
	parent_changes = 0U;
	last_change_lost = false;
	memset(&wdt_record, 0, sizeof(wdt_record));
	wdt_caught = false;
	work_running = NULL;
	fake_current_thread = NULL;
	fake_mac_counters = (otMacCounters){0};
	fake_mle_counters = (otMleCounters){0};
}

static const char *format(const struct diag_link *link, int32_t soil_mv)
{
	size_t length = diag_format(payload, sizeof(payload), link, "registered", soil_mv, "battery", 6, 14020, 3, 3712, 0);

	payload[length] = '\0';
	return payload;
}

static const struct diag_link detached = {.role = "detached"};

/* ---------------------------------------------------------------- tests */

static void test_reset_causes(void)
{
	static const struct
	{
		uint32_t flags;
		enum diag_reset cause;
	} cases[] = {
		{0, DIAG_RESET_POWER},
		{RESET_POR, DIAG_RESET_POWER},
		{RESET_BROWNOUT, DIAG_RESET_POWER},
		{RESET_PIN, DIAG_RESET_PIN},
		{RESET_SOFTWARE, DIAG_RESET_SOFT},
		{RESET_WATCHDOG, DIAG_RESET_WATCHDOG},
		{RESET_WATCHDOG | RESET_PIN, DIAG_RESET_WATCHDOG}, // the most telling one
		{RESET_CPU_LOCKUP | RESET_SOFTWARE, DIAG_RESET_LOCKUP},
		{RESET_LOW_POWER_WAKE, DIAG_RESET_OTHER},
	};

	for (size_t i = 0U; i < ARRAY_SIZE(cases); i++)
	{
		reset_module();
		fake_reset_cause = cases[i].flags;
		diag_init();
		CHECK_EQ(diag_reset_cause(), cases[i].cause);
		CHECK_EQ(fake_reset_cause, 0); // cleared, so the next boot sees only its own
	}
}

static void test_each_boot_is_counted(void)
{
	reset_module();
	diag_init();
	CHECK_EQ(fake_boot_counts, 1);
	CHECK_STR(format(&detached, 1696), "boots=12,up=0,reset=power,role=detached,srp=registered,soil_mv=1696,power=battery,button_s=6,pump_ms=14020,pump_s=3,observers=3,vbat=3712,failed=0,parents=0,tx=0,retry=0,tx_fail=0,cca=0,attach=0");
}

static void test_a_crash_is_recorded_for_the_next_boot(void)
{
	z_arch_esf_t esf = {.basic = {.pc = 0x0001a2b4}};

	reset_module();
	k_sys_fatal_error_handler(3, &esf);
	CHECK_EQ(fake_reboots, 1);

	/* The next boot: a software reset, which the record turns into a crash */
	crashed = false;
	fake_reset_cause = RESET_SOFTWARE;
	diag_init();
	CHECK_EQ(diag_reset_cause(), DIAG_RESET_CRASH);
	CHECK_STR(format(&detached, -1), "boots=12,up=0,reset=crash,fault=3@0001a2b4,role=detached,srp=registered,soil_mv=-1,power=battery,button_s=6,pump_ms=14020,pump_s=3,observers=3,vbat=3712,failed=0,parents=0,tx=0,retry=0,tx_fail=0,cca=0,attach=0");

	/* Read once: the boot after that is an ordinary one */
	fake_reset_cause = RESET_SOFTWARE;
	diag_init();
	CHECK_EQ(diag_reset_cause(), DIAG_RESET_SOFT);
	CHECK(strstr(format(&detached, -1), "fault") == NULL);
}

static void test_a_damaged_record_is_not_a_crash(void)
{
	reset_module();
	crash = (struct crash_record){.magic = CRASH_MAGIC, .reason = 3, .pc = 0x1234, .check = 0};
	fake_reset_cause = RESET_POR; // RAM after a power loss
	diag_init();
	CHECK_EQ(diag_reset_cause(), DIAG_RESET_POWER);
	CHECK_EQ(crash.magic, 0); // cleared anyway
}

static void test_a_crash_without_a_frame(void)
{
	reset_module();
	k_sys_fatal_error_handler(4, NULL);
	diag_init();
	CHECK_EQ(diag_reset_cause(), DIAG_RESET_CRASH);
	CHECK(strstr(format(&detached, 0), "fault=4@00000000") != NULL);
}

static void test_the_link_to_the_parent(void)
{
	struct diag_link link;

	reset_module();
	fake_device_role = OT_DEVICE_ROLE_CHILD;
	fake_rloc16 = 0x5c01;
	fake_parent = (otRouterInfo){.mRloc16 = 0x5c00, .mLinkQualityIn = 3, .mLinkQualityOut = 1};
	fake_parent_rssi = -62;
	fake_parent_last_rssi = -60;
	diag_link_read(&fake_ot_instance, &link);
	CHECK(link.attached);
	CHECK_STR(link.role, "child");
	diag_init();
	fake_uptime_ms = 3600500;
	CHECK_STR(format(&link, 1696),
		  "boots=12,up=3600,reset=power,role=child,srp=registered,rloc=5c01,parent=5c00,rssi=-62,last_rssi=-60,lq=3,lq_out=1,soil_mv=1696,power=battery,button_s=6,pump_ms=14020,pump_s=3,observers=3,vbat=3712,failed=0,parents=0,tx=0,retry=0,tx_fail=0,cca=0,attach=0");

	fake_device_role = OT_DEVICE_ROLE_DETACHED;
	diag_link_read(&fake_ot_instance, &link);
	CHECK(!link.attached);
	CHECK_EQ(link.rloc16, 0);
	CHECK_STR(link.role, "detached");
}

static void test_the_watchdog_says_what_was_running(void)
{
	static struct k_thread idle = {.name = "idle"};
	static struct k_thread busy = {.name = "mcumgr smp,x=y/z long"};

	/* The sample handler was waiting for something (the CPU idle) when the watchdog fired */
	reset_module();
	fake_current_thread = &idle;
	diag_work_enter("sample");
	diag_watchdog_timeout();
	diag_work_leave();
	fake_reset_cause = RESET_WATCHDOG;
	diag_init();
	CHECK_EQ(diag_reset_cause(), DIAG_RESET_WATCHDOG);
	CHECK(strstr(format(&detached, 0), ",reset=watchdog,wdt=sample/idle,role=") != NULL);

	/* Read once */
	fake_reset_cause = RESET_WATCHDOG;
	diag_init();
	CHECK(strstr(format(&detached, 0), "wdt=") == NULL);

	/* No handler running, another thread kept the CPU: its name cut, and kept to one value */
	fake_current_thread = &busy;
	diag_watchdog_timeout();
	fake_reset_cause = RESET_WATCHDOG;
	diag_init();
	CHECK(strstr(format(&detached, 0), ",wdt=-/mcumgr_smp_,") != NULL);

	/* Without thread names */
	fake_current_thread = NULL;
	diag_work_enter("push");
	diag_watchdog_timeout();
	diag_work_leave();
	fake_reset_cause = RESET_WATCHDOG;
	diag_init();
	CHECK(strstr(format(&detached, 0), ",wdt=push/-,") != NULL);

	/* A record after another kind of reset isn't that reset's, nor the next watchdog's */
	diag_watchdog_timeout();
	fake_reset_cause = RESET_SOFTWARE;
	diag_init();
	CHECK(strstr(format(&detached, 0), "wdt=") == NULL);
	fake_reset_cause = RESET_WATCHDOG;
	diag_init();
	CHECK(strstr(format(&detached, 0), "wdt=") == NULL);

	/* A damaged one (RAM that didn't keep it) */
	fake_current_thread = &idle;
	diag_watchdog_timeout();
	wdt_record.work[0] ^= 1;
	fake_reset_cause = RESET_WATCHDOG;
	diag_init();
	CHECK_EQ(diag_reset_cause(), DIAG_RESET_WATCHDOG);
	CHECK(strstr(format(&detached, 0), "wdt=") == NULL);
	fake_current_thread = NULL;
}

static void test_the_radio_counters(void)
{
	struct diag_link link;

	/* Read whether attached or not: a board looking for a parent counts its attach attempts */
	reset_module();
	fake_device_role = OT_DEVICE_ROLE_DETACHED;
	fake_mac_counters = (otMacCounters){.mTxAckRequested = 5210, .mTxRetry = 96, .mTxDirectMaxRetryExpiry = 3,
					    .mTxIndirectMaxRetryExpiry = 1, .mTxErrCca = 2, .mTxErrBusyChannel = 1};
	fake_mle_counters.mAttachAttempts = 4;
	diag_link_read(&fake_ot_instance, &link);
	CHECK(!link.attached);
	diag_init();
	CHECK(strstr(format(&link, 0), ",parents=0,tx=5210,retry=96,tx_fail=4,cca=3,attach=4") != NULL);
	fake_mac_counters = (otMacCounters){0};
	fake_mle_counters = (otMleCounters){0};
}

static void test_parent_changes_and_why(void)
{
	reset_module();
	diag_init();
	fake_device_role = OT_DEVICE_ROLE_CHILD;
	fake_parent = (otRouterInfo){.mRloc16 = 0x5c00, .mLinkQualityIn = 3};
	diag_thread_changed(&fake_ot_instance); // its first parent: no change
	CHECK(strstr(format(&detached, 1), ",parents=0") != NULL);
	CHECK(strstr(format(&detached, 1), "parent_why") == NULL);

	fake_parent.mRloc16 = 0x6000; // another, without detaching: parent search found a better one
	diag_thread_changed(&fake_ot_instance);
	CHECK(strstr(format(&detached, 1), ",parents=1,parent_why=better") != NULL);

	fake_device_role = OT_DEVICE_ROLE_DETACHED; // lost it...
	diag_thread_changed(&fake_ot_instance);
	fake_device_role = OT_DEVICE_ROLE_CHILD;    // ...then another
	fake_parent.mRloc16 = 0x7000;
	diag_thread_changed(&fake_ot_instance);
	CHECK(strstr(format(&detached, 1), ",parents=2,parent_why=lost") != NULL);

	fake_device_role = OT_DEVICE_ROLE_DETACHED; // lost, then the same one back: no change
	diag_thread_changed(&fake_ot_instance);
	fake_device_role = OT_DEVICE_ROLE_CHILD;
	diag_thread_changed(&fake_ot_instance);
	CHECK(strstr(format(&detached, 1), ",parents=2,") != NULL);
	fake_device_role = OT_DEVICE_ROLE_DISABLED;
}

static void test_why_it_forgot_its_network(void)
{
	reset_module();
	diag_init();
	CHECK(strstr(format(&detached, 1), "forgot") == NULL); // never did
	fake_forgot = (struct device_forgot_record){.reason = FORGOT_BUTTON, .boot = 12};
	CHECK(strstr(format(&detached, 1), ",forgot=button@12") != NULL);
	fake_forgot = (struct device_forgot_record){.reason = FORGOT_REQUEST, .boot = 40};
	CHECK(strstr(format(&detached, 1), ",forgot=app@40") != NULL);
}

static void test_a_small_buffer_gets_whole_fields(void)
{
	size_t length;

	reset_module();
	diag_init();
	length = diag_format(payload, 20, &detached, "off", 1696, "charging", 6, 14020, 3, 3712, 0);
	payload[length] = '\0';
	CHECK_STR(payload, "");                      // the first field doesn't fit at all
	length = diag_format(payload, 52, &detached, "off", 1696, "charging", 6, 14020, 3, 3712, 0);
	payload[length] = '\0';
	CHECK_STR(payload, "boots=12,up=0,reset=power,role=detached,srp=off"); // no half field
	CHECK_EQ(diag_format(payload, 0, &detached, "off", 0, "charging", 6, 14020, 3, -1, 0), 0);
	length = diag_format(payload, sizeof(payload), &detached, "off", 1696, "charging", 6, 14020, 3, 3712, 0);
	payload[length] = '\0';
	CHECK(strstr(payload, ",soil_mv=1696,power=charging,button_s=6") != NULL);
}

static void test_the_battery_voltage_and_the_sensors_that_failed(void)
{
	size_t length;

	reset_module();
	diag_init();
	/* No voltage from the gauge, the gauge and the soil sensor not read: the fleet manager shows them
	 * as unknown rather than as 0 % */
	length = diag_format(payload, sizeof(payload), &detached, "off", -1, "battery", 0, 0, 3, -1,
			     6U /* SENSOR_FUEL_GAUGE | SENSOR_SOIL */);
	payload[length] = '\0';
	CHECK(strstr(payload, ",vbat=-1,failed=6") != NULL);
	CHECK(strstr(payload, ",soil_mv=-1,") != NULL);
	/* The longest payload still fits whole, the new fields included: after a crash, attached */
	{
		z_arch_esf_t esf = {.basic = {.pc = 0xffffffff}};

		k_sys_fatal_error_handler(255, &esf);
		fake_reset_cause = RESET_SOFTWARE;
	}
	{
		struct diag_link longest = {.role = "detached", .attached = true, .rloc16 = 0xffff, .parent_rloc16 = 0xffff,
					    .parent_rssi = -128, .last_rssi = -128, .link_quality = 3, .link_quality_out = 3};
		static char big[400]; /* DIAG_PAYLOAD_MAX_SIZE (coap_resources.h) */
		static struct k_thread longest_thread = {.name = "a thread with a long name"};

		fake_boots = 4294967294U;
		diag_init();
		CHECK_EQ(diag_reset_cause(), DIAG_RESET_CRASH);
		/* A crash and a watchdog record can't both be: the longest is with each. The record's
		 * part: as long as the crash's and more */
		fake_current_thread = &longest_thread;
		diag_work_enter("normal_poll");
		diag_watchdog_timeout();
		diag_work_leave();
		wdt_caught = true;
		last_wdt = wdt_record;
		fake_current_thread = NULL;
		longest.tx = longest.retry = longest.tx_fail = longest.cca = 4294967295U;
		longest.attach = 65535U;
		fake_uptime_ms = 4294967295000LL;
		length = diag_format(big, sizeof(big), &longest, "registering", -32768, "charging", 4294967295U,
				     4294967295U, 255, 32767, 7);
		CHECK(length < sizeof(big));
		big[length] = '\0';
		CHECK(strstr(big, ",vbat=32767,failed=7") != NULL);
		CHECK(strstr(big, "fault=255@ffffffff") != NULL);
		CHECK(strstr(big, ",wdt=normal_poll/a_thread_wi,") != NULL);
		CHECK(strstr(big, ",tx=4294967295,retry=4294967295,tx_fail=4294967295,cca=4294967295,attach=65535") != NULL);
	}
	fake_uptime_ms = 0;
}

int main(void)
{
	RUN_TEST(test_reset_causes);
	RUN_TEST(test_the_watchdog_says_what_was_running);
	RUN_TEST(test_the_radio_counters);
	RUN_TEST(test_parent_changes_and_why);
	RUN_TEST(test_why_it_forgot_its_network);
	RUN_TEST(test_the_battery_voltage_and_the_sensors_that_failed);
	RUN_TEST(test_each_boot_is_counted);
	RUN_TEST(test_a_crash_is_recorded_for_the_next_boot);
	RUN_TEST(test_a_damaged_record_is_not_a_crash);
	RUN_TEST(test_a_crash_without_a_frame);
	RUN_TEST(test_the_link_to_the_parent);
	RUN_TEST(test_a_small_buffer_gets_whole_fields);
	return TEST_RESULT();
}
