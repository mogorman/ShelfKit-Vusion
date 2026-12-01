/**
 * @file main.c
 * @brief Panel bring-up: settle the e-paper fully red, then black, then blank.
 *
 * Verifies the display can be driven and forces each colour in with repeated
 * full refreshes. Sequence, looping:
 *
 *   clear once, then flash red several times   -> completely red
 *   clear once, then flash black several times -> completely black
 *   flash clear several times                  -> completely blank
 *
 * Each refresh runs the tag's full image lifecycle AND a hard power-on reset:
 *
 *   RST held low, panel rail (PA5 / U4) off ~1 s to fully discharge,
 *   rail on with RST still in reset, then RST released and settled,
 *   epd_open() (init + power on), fill both planes + refresh,
 *   epd_sleep() (power off / deep sleep), rail off.
 *
 * Just initialising once and re-issuing data + 0x12 only takes the first
 * refresh; the IL0373 ignores later updates without a fresh reset/power-on.
 *
 * No radio and no UART in this build: PB5 is the panel's RST *and* the host
 * UART RX on this board (signal-list.md). With the UART off PB5 is free - but
 * if the ESP32 flasher is still relaying, its TX drives PB5 high and fights the
 * reset, so replug the ESP32 (or power the board on its own) when testing.
 *
 * Each refresh is ~15 s; the blue LED (PB7) toggles once per refresh as a
 * liveness mark that does not depend on the panel.
 */
#include <ax8052f143.h>
#include <libmftypes.h>
#include <libmfflash.h>
#include "epd.h"
#include "spi.h"
#include "pwr.h"
#include "board.h"

#define REPEATS  3u      /* extra full refreshes per colour after the clear */

/* Hard power-on reset: RST low, supply off long enough to discharge, supply on
 * with RST still asserted, then release and settle. */
static void hard_reset(void)
{
    uint16_t i;

    DIRB |= 0x20;                    /* PB5 = RST, output */
    EPD_RST = 0;                     /* assert reset */
    pwr_init();                      /* panel rail off */
    for (i = 0; i < 1000; i++)       /* ~1 s unpowered */
        delay(1000);
    pwr_on();                        /* rail on, still held in reset */
    for (i = 0; i < 150; i++)        /* ~150 ms powered + reset */
        delay(1000);
    EPD_RST = 1;                     /* release reset */
    for (i = 0; i < 150; i++)        /* let it settle before init */
        delay(1000);
}

static void draw(uint8_t bw, uint8_t red)
{
    PORTB ^= 0x80;                   /* heartbeat: one toggle per refresh */

    hard_reset();
    spi_init();
    epd_open();                      /* RST pulse + IL0373 init + power on */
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
