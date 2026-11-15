/*
 * Yann T.
 *
 * sensors.h
 *
 * Soil moisture (ADC on J5), battery (MAX17048) and air temperature/humidity (HDC1080).
 * The sensors are sampled periodically from the system work queue; readers get the
 * latest samples without waiting.
 */

#ifndef SENSORS_H_
#define SENSORS_H_

#include <stdint.h>
#include <zephyr/sys/util.h>

/* Bits returned by sensors_init() for each sensor that is not available */
#define SENSOR_AIR BIT(0)        // HDC1080
#define SENSOR_FUEL_GAUGE BIT(1) // MAX17048
#define SENSOR_SOIL BIT(2)       // ADC or sensor power switch

/* A reading a missing or failing sensor gives: not 0, which looks like a real value (an empty
 * battery, a dry soil), but one no sensor gives. The 'data' and 'hist' payloads carry them as they
 * are, and 'diag' says which sensors failed ('failed', SENSOR_* bits). */
#define SENSOR_UNKNOWN 0xFFU          // a percentage that wasn't read
#define SENSOR_UNKNOWN_TEMP INT8_MIN  // a temperature that wasn't read (real ones are clamped above it)

/* Latest readings */
struct sensors_data
{
	uint8_t soil_moisture; // %, 0 = dry, 100 = wet; SENSOR_UNKNOWN if not read
	uint8_t battery_soc;   // %; SENSOR_UNKNOWN if not read
	uint8_t air_humidity;  // %; SENSOR_UNKNOWN if not read
	int8_t temperature;    // degC; SENSOR_UNKNOWN_TEMP if not read
	int16_t soil_mv;       // the soil sensor's output (mV), for calibrating; -1 if not read
	int16_t battery_mv;    // the battery's voltage from the fuel gauge (mV); -1 if not read
	uint8_t failed;        // SENSOR_* bits of the sensors not read in this sample (missing, or failed)
	uint32_t samples;      // samples taken since boot
};

/* Called after each sample, from the system work queue (or from sensors_start() for the first). */
typedef void (*sensors_sampled_cb_t)(const struct sensors_data *data);

/* Sets the function called after each sample (before sensors_start(), to have the first). */
void sensors_set_sampled_cb(sensors_sampled_cb_t cb);

/* Checks the sensors and configures the soil sensor power outputs (off).
 * Returns a mask of the SENSOR_* bits that are not available (0 if all are). */
uint32_t sensors_init(void);

/* Takes a first sample now (blocking, about SOIL_POWER_UP_MS), then every sampling period
 * (the 'sample_s' setting) from the system work queue. */
void sensors_start(void);

/* Takes a sample as soon as possible, from the system work queue (does not wait for it). */
void sensors_sample_now(void);

/* Restarts the sampling period from now: after the 'sample_s' setting changed. */
void sensors_reschedule(void);

/* Returns the latest readings. Safe to call from any thread. */
struct sensors_data sensors_get(void);

#endif // SENSORS_H_
