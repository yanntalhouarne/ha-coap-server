/*
 * Yann T.
 *
 * buzzer.h
 *
 * Piezo buzzer on PWM0 (P0.12, Q3).
 */

#ifndef BUZZER_H_
#define BUZZER_H_

#include <stdbool.h>
#include <stdint.h>

enum buzzer_sound
{
	BUZZER_PUMP,      // the pump starts
	BUZZER_CONNECTED, // first successful SRP registration
	BUZZER_PING,      // 'ping' PUT with payload '1'
	BUZZER_FORGET,    // S1 held at boot: the network is forgotten
	BUZZER_POWER_ON,  // the board just started: two short beeps, at once
	BUZZER_NOT_JOINED, // no network yet after the first retries: open a joining window
	BUZZER_LOST_NETWORK, // it had its network, and has heard no parent for a while (out of range?)
	BUZZER_COUNT
};

/* Plays 'sound' in the background. Returns false if another sound is already playing. */
bool buzzer_play(enum buzzer_sound sound);

/* Sets a continuous tone on (50% duty cycle) or off. For the boot jingle. */
void buzzer_tone(uint32_t frequency_khz, bool on);

#endif // BUZZER_H_
