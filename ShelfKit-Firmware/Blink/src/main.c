/**
 * @file main.c
 * @brief Panel bring-up: cycle the e-paper red -> black -> clear every ~10 s.
 *
 * Verifies the display can be driven at all. No radio and no UART in this
 * build: PB5 is the panel's RST *and* the host UART RX on this board
 * (signal-list.md), so with the UART off PB5 is free and this drives the panel
 * exactly the way the tag's boot demo does - epd_open() pulses PB5 as RST, and
 * the supply rail (PA5 / U4, active low) is power-cycled first as a second
 * reset. If nothing changes on the glass, the panel/RST/rail wiring is the
 * fault, not the firmware (epd_refresh() would report EPD_BUSY_NONE).
 *
 * The IL0373 refresh takes ~15 s per colour, so each colour is visible for
 * that plus the 10 s hold - one full cycle is about a minute.
 */
#include <ax8052f143.h>
#include <libmftypes.h>
#include <libmfflash.h>
#include "epd.h"
#include "spi.h"
#include "pwr.h"

#define HOLD_MS  10000u

static void wait_ms(uint16_t ms)
{
    while (ms--)
        delay(1000);      /* libmf delay(): ~1 ms at the ~20 MHz FRC */
}

/* Toggle the blue LED (PB7) once per colour: a liveness mark that does not
 * depend on the panel working. */
static void beat(void)
{
    PORTB ^= 0x80;
}

void main(void)
{
    uint16_t i;

    flash_apply_calibration();   /* FRC to its factory ~20 MHz trim */
    CLKCON = 0x00;               /* CPU on FRC, no prescaler */

    /* Power the panel rail (PA5/U4, active low). Off for 250 ms then on and let
     * it ramp - the rail cycle is the reset the hub path relies on. */
    pwr_init();
    for (i = 0; i < 250; i++)
        delay(1000);
    pwr_on();
    for (i = 0; i < 100; i++)
        delay(1000);

    spi_init();
    epd_open();                  /* RST pulse on PB5 + IL0373 init */

    for (;;) {
        beat();
        epd_clear(0xFF, 0x00);   /* red   */
        wait_ms(HOLD_MS);

        beat();
        epd_clear(0x00, 0xFF);   /* black */
        wait_ms(HOLD_MS);

        beat();
        epd_clear(0xFF, 0xFF);   /* clear / white */
        wait_ms(HOLD_MS);
    }
}
