/**
 * @file main.c
 * @brief Panel bring-up: clear the e-paper with one fixed fill, blink the result.
 *
 * Back on the plain bootloader clock (flash_apply_calibration + CLKCON=0 +
 * turn_off_xosc) - that was the setup that actually moved the panel; the
 * free-run and crystal-slaved FRC experiments regressed it to no BUSY. The panel
 * is brought up once and then NEVER powered off or slept: every build so far
 * trusted BUSY, got NONE after ~3 s and cut the rail mid-refresh, aborting the
 * ~15 s waveform (the partial top-edge image). This build holds the rail so the
 * refresh always completes, and re-clears the white fill every ~23 s.
 *
 *     0xFF, 0xFF   what the tag calls "clean white"
 *     0x00, 0x00   fully inverted
 *     0x00, 0xFF   BW inverted, red as-is
 *     0xFF, 0x00   BW as-is, red inverted
 *
 * White LED is PB0 (not a debug/UART pin), so it reads out the refresh result:
 * 1 = NONE (no BUSY), 2 = DONE, 3 = TIMEOUT. No radio/UART: PB5 is panel RST and
 * host UART RX here, so the UART must stay off for the reset to reach the panel.
 */
#include <ax8052f143.h>
#include <libmftypes.h>
#include <libmfflash.h>
#include "epd.h"
#include "spi.h"
#include "pwr.h"
#include "board.h"

/* The one fill to try. The official GDEW026Z39 demo's clean is (FF,FF) - the
 * earlier "darker" reading was the refresh being aborted early, not polarity. */
#define TEST_BW   0xFF
#define TEST_RED  0xFF

static void wait_ms(uint16_t ms)
{
    while (ms--)
        delay(1000);      /* libmf delay(): ~1 ms at the ~20 MHz FRC */
}

static void led(int on)
{
    if (on)
        PORTB |= 0x01;              /* white LED, PB0, active high */
    else
        PORTB &= (uint8_t)~0x01;
}

static void blink(uint8_t n)
{
    uint8_t k;

    for (k = 0; k <= n; k++) {
        led(1);
        wait_ms(200);
        led(0);
        wait_ms(300);
    }
}

void main(void)
{
    uint8_t st;

    flash_apply_calibration();   /* FRC to its factory ~20 MHz trim */
    CLKCON = 0x00;               /* CPU on FRC, no prescaler */
    turn_off_xosc();             /* bootloader leaves XOSC on PA0/PA1 = panel D/C, CS */

    /* Pin mode, set explicitly rather than trusting what the vendor start-up left:
     *  ANALOGA: analog vs digital per pin. PA0 (D/C), PA1 (CS), PA5 (panel rail)
     *           must be digital or they do not drive the glass at all.
     *  PALTx:   peripheral (1) vs PORT latch (0) when DIRx = 1 (datasheet fig. 10).
     *           PA0/PA1/PA5, PB1/PB5, PC0 are GPIO; PC1/PC2/PC3 are the SPI pins.
     *           PB2 (BUSY) is an input and needs no alternate function. */
    ANALOGA &= (uint8_t)~0x23;
    PALTA   &= (uint8_t)~0x23;
    PALTB   &= (uint8_t)~0x26;
    PALTC   &= (uint8_t)~0x01;
    PALTC   |=  0x0E;

    /* Park the on-die AX5043 off the shared SPI bus (see shelfhw_init). */
    DPS = 0;
    GPIOENABLE = 1;
    PORTR = 0x0B;
    DIRR = 0x15;
    PALTRADIO = 0x00;

    DIRB |= 0x01;                /* white LED output */
    led(0);

    /* Bring the panel up once and keep it powered. */
    pwr_init();
    pwr_on();
    wait_ms(100);
    spi_init();
    epd_open();

    for (;;) {
        st = epd_clear(TEST_BW, TEST_RED);    /* planes + 0x12 refresh */
        blink(st);                            /* 1 NONE, 2 DONE, 3 TIMEOUT */
        /* No epd_sleep, no pwr_off, ever: every build so far trusted BUSY,
         * got NONE after ~3 s and powered the panel off mid-waveform, aborting
         * the ~15 s refresh (partial top-edge image). Leaving the rail on lets
         * the refresh finish whatever BUSY reports; the next clear starts
         * >= 20 s later so refreshes never overlap. */
        wait_ms(20000);
    }
}
