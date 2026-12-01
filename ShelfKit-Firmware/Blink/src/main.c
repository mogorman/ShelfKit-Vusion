/**
 * @file main.c
 * @brief Minimal AX8052 blink - bring-up / flash validation, no radio/panel/flash.
 *
 * Toggles the blue (PB7) LED. Polarity-agnostic: it blinks either way, so it
 * works before the LED's active-high/low is known. ~0.1 Hz (10 s period).
 */
#include <ax8052f143.h>
#include <libmftypes.h>
#include <libmfflash.h>

/* PB7 = blue (signal-list.md). Also a DebugLink pin, so this blink drives it. */
#define LED_ON   do { PORTB |= 0x80; } while (0)
#define LED_OFF  do { PORTB &= (uint8_t)~0x80; } while (0)

static void wait_ms(uint16_t ms)
{
    while (ms--)
        delay(1000);      /* libmf: ~1 ms per call, calibrated to FRC at ~20 MHz */
}

void main(void)
{
    flash_apply_calibration();   /* FRC to its factory ~20 MHz trim */
    CLKCON = 0x00;               /* CPU on FRC, no prescaler */
    DIRB |= 0x80;                /* PB7 output */
    for (;;) {
        LED_ON;
        wait_ms(5000);
        LED_OFF;
        wait_ms(5000);
    }
}
