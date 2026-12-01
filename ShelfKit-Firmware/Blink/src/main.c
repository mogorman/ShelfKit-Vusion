/**
 * @file main.c
 * @brief Panel bring-up: settle the e-paper fully red, then black, then blank.
 *
 * Verifies the display can be driven, and drives each colour in with repeated
 * full refreshes so the ink really settles (one refresh leaves a half-turned
 * pixel grey). Sequence, looping:
 *
 *   clear once, then flash red several times   -> completely red
 *   clear once, then flash black several times -> completely black
 *   flash clear several times                  -> completely blank
 *
 * No radio and no UART in this build: PB5 is the panel's RST *and* the host
 * UART RX on this board (signal-list.md), so with the UART off PB5 is free and
 * this drives the panel exactly the way the tag's boot demo does - epd_open()
 * pulses PB5 as RST, and the supply rail (PA5 / U4, active low) is power-cycled
 * first as a second reset.
 *
 * Each IL0373 refresh takes ~15 s, so one colour is ~4 refreshes (~1 min) and a
 * full red->black->blank cycle is a few minutes. The blue LED (PB7) toggles on
 * every refresh as a liveness mark that does not depend on the panel.
 */
#include <ax8052f143.h>
#include <libmftypes.h>
#include <libmfflash.h>
#include "epd.h"
#include "spi.h"
#include "pwr.h"

#define REPEATS  3u      /* extra full refreshes per colour after the clear */

static void wait_ms(uint16_t ms)
{
    while (ms--)
        delay(1000);      /* libmf delay(): ~1 ms at the ~20 MHz FRC */
}

/* One full-plane fill + refresh; toggles the blue LED so there is a sign of
 * life even if the panel never reacts. */
static void show(uint8_t bw, uint8_t red)
{
    PORTB ^= 0x80;
    epd_clear(bw, red);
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
        /* Completely red: clear, then drive red in with repeated refreshes. */
        show(0xFF, 0xFF);
        for (i = 0; i < REPEATS; i++)
            show(0xFF, 0x00);

        /* Completely black. */
        show(0xFF, 0xFF);
        for (i = 0; i < REPEATS; i++)
            show(0x00, 0xFF);

        /* Completely blank: repeated clears. */
        for (i = 0; i <= REPEATS; i++)
            show(0xFF, 0xFF);
    }
}
