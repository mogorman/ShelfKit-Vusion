/**
 * @file main.c
 * @brief Pin readback diagnostic - reports on the white LED (PB0).
 *
 * Each cycle runs six tests. The white LED blinks the result of each:
 *
 *   T1 rail     PA5 (panel supply) after pwr_on:        1 = low (on), 2 = high (off)
 *   T2 D/C      PA0 output loopback into PINA:          1 = follows, 2 = does not
 *   T3 CS       PA1 output loopback into PINA:          1 = follows, 2 = does not
 *   T4 RST      PB5 output loopback into PINB:          1 = follows, 2 = does not
 *   T5 BUSY     PB2 idle level before any command:      1 = low, 2 = high
 *   T6 BUSY     PB2 edges while sending 0x71 for 2 s:   N blinks = N edges (max 9),
 *                                                       one long 1 s pulse = 0 edges
 *
 * T2-T4 test the MCU pin itself, with no panel attached to the result: if the
 * readback does not follow the output, that pin is not driving as a GPIO.
 * T5/T6 test whether the panel's BUSY line reaches PB2 at all.
 *
 * Temporary: the normal clear loop is parked; restore it once this is understood.
 */
#include <ax8052f143.h>
#include <libmftypes.h>
#include <libmfflash.h>
#include "epd.h"
#include "spi.h"
#include "pwr.h"
#include "board.h"

static void wait_ms(uint16_t ms)
{
    while (ms--)
        delay(1000);      /* libmf delay(): ~1 ms at the ~20 MHz FRC */
}

static void led(uint8_t on)
{
    if (on)
        PORTB |= 0x01;
    else
        PORTB &= (uint8_t)~0x01;
}

/* n short blinks; n == 0 is one long pulse (the "nothing" code). */
static void report(uint8_t n)
{
    uint8_t k;

    if (n == 0) {
        led(1);
        wait_ms(1000);
        led(0);
        return;
    }
    for (k = 0; k < n; k++) {
        led(1);
        wait_ms(200);
        led(0);
        wait_ms(300);
    }
}

static void gap(void)
{
    wait_ms(1500);
}

void main(void)
{
    uint8_t ok;
    uint8_t n;
    uint8_t prev;
    uint8_t cur;
    uint8_t edges;
    uint16_t i;

    flash_apply_calibration();
    CLKCON = 0x00;
    turn_off_xosc();

    /* Pin mode, explicit (see the previous revision for the reasoning). */
    ANALOGA &= (uint8_t)~0x23;
    PALTA   &= (uint8_t)~0x23;
    PALTB   &= (uint8_t)~0x26;
    PALTC   &= (uint8_t)~0x01;
    PALTC   |=  0x0E;

    DPS = 0;
    GPIOENABLE = 1;
    PORTR = 0x0B;
    DIRR = 0x15;
    PALTRADIO = 0x00;

    DIRB |= 0x01;             /* white LED output */
    led(0);

    for (;;) {
        /* T1: rail. Start it from off so the level means something. */
        pwr_init();
        pwr_on();
        wait_ms(100);
        report((PINA & 0x20) ? 2 : 1);
        gap();

        /* T2: D/C (PA0) loopback. */
        DIRA |= 0x01;
        PORTA |= 0x01;
        wait_ms(2);
        ok = (PINA & 0x01) ? 1 : 0;
        PORTA &= (uint8_t)~0x01;
        wait_ms(2);
        ok = ok && !(PINA & 0x01);
        report(ok ? 1 : 2);
        gap();

        /* T3: CS (PA1) loopback. */
        DIRA |= 0x02;
        PORTA |= 0x02;
        wait_ms(2);
        ok = (PINA & 0x02) ? 1 : 0;
        PORTA &= (uint8_t)~0x02;
        wait_ms(2);
        ok = ok && !(PINA & 0x02);
        report(ok ? 1 : 2);
        gap();

        /* T4: RST (PB5) loopback. Only PB5 is written; PB0 (LED) is untouched. */
        DIRB |= 0x20;
        PORTB |= 0x20;
        wait_ms(2);
        ok = (PINB & 0x20) ? 1 : 0;
        PORTB &= (uint8_t)~0x20;
        wait_ms(2);
        ok = ok && !(PINB & 0x20);
        report(ok ? 1 : 2);
        gap();

        /* T5: BUSY idle level, no command sent since reset. */
        report((PINB & 0x04) ? 2 : 1);
        gap();

        /* T6: BUSY edges while the panel is initialised and polled with 0x71. */
        epd_open();
        prev = (PINB & 0x04) ? 1 : 0;
        edges = 0;
        for (i = 0; i < 2000; i++) {
            if ((i & 63) == 0) {
                EPD_DC = 0;
                spi_select(SPI_DEV_EPD);
                spi_transfer(0x71);
                spi_deselect(SPI_DEV_EPD);
                EPD_DC = 1;
            }
            cur = (PINB & 0x04) ? 1 : 0;
            if (cur != prev) {
                edges++;
                prev = cur;
            }
            delay(1000);
        }
        n = (edges > 9) ? 9 : edges;
        report(n);
        epd_sleep();
        pwr_off();
        wait_ms(4000);
    }
}
