/**
 * @file main.c
 * @brief Panel bring-up: settle the e-paper fully red, then black, then blank.
 *
 * Verifies the display can be driven, and drives each colour in with repeated
 * full refreshes so the ink really settles. Sequence, looping:
 *
 *   clear once, then flash red several times   -> completely red
 *   clear once, then flash black several times -> completely black
 *   flash clear several times                  -> completely blank
 *
 * Every refresh re-runs the whole image lifecycle the tag uses: power-cycle the
 * panel rail (PA5 / U4, active low) as a reset, epd_open() (RST pulse on PB5 +
 * IL0373 init + power on), fill both planes and refresh, then epd_sleep() (power
 * off) and drop the rail. Initialising once and re-issuing only the data+0x12
 * refresh does NOT work here: the panel takes the first refresh and then ignores
 * the rest, so it looks stuck on one colour.
 *
 * No radio and no UART in this build: PB5 is the panel's RST *and* the host UART
 * RX on this board (signal-list.md), so with the UART off PB5 is free.
 *
 * Each IL0373 refresh is ~15 s; the blue LED (PB7) toggles once per refresh as a
 * liveness mark that does not depend on the panel.
 */
#include <ax8052f143.h>
#include <libmftypes.h>
#include <libmfflash.h>
#include "epd.h"
#include "spi.h"
#include "pwr.h"

#define REPEATS  3u      /* extra full refreshes per colour after the clear */

static void draw(uint8_t bw, uint8_t red)
{
    uint16_t i;

    PORTB ^= 0x80;                   /* heartbeat: one toggle per refresh */

    /* Reset by cycling the supply rail: off for 250 ms, then on and let it ramp. */
    pwr_init();
    for (i = 0; i < 250; i++)
        delay(1000);
    pwr_on();
    for (i = 0; i < 100; i++)
        delay(1000);

    spi_init();
    epd_open();                      /* RST pulse on PB5 + IL0373 init + power on */
    epd_clear(bw, red);              /* both planes + 0x12 refresh, waits for BUSY */
    epd_sleep();                     /* power off + deep sleep */
    pwr_off();                       /* rail off */
}

void main(void)
{
    uint16_t i;

    flash_apply_calibration();   /* FRC to its factory ~20 MHz trim */
    CLKCON = 0x00;               /* CPU on FRC, no prescaler */

    for (;;) {
        /* Completely red: clear, then drive red in with repeated refreshes. */
        draw(0xFF, 0xFF);
        for (i = 0; i < REPEATS; i++)
            draw(0xFF, 0x00);

        /* Completely black. */
        draw(0xFF, 0xFF);
        for (i = 0; i < REPEATS; i++)
            draw(0x00, 0xFF);

        /* Completely blank: repeated clears. */
        for (i = 0; i <= REPEATS; i++)
            draw(0xFF, 0xFF);
    }
}
