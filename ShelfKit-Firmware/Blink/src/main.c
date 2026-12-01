/**
 * @file main.c
 * @brief Panel bring-up: clear the e-paper, report the refresh result on the white LED.
 *
 * Each cycle follows the known-working sequence for this panel (andrei-tatar
 * imagotag-hack, GDEW026Z39 demo): power the panel, let the rail settle 1 s,
 * reset, init, fill both planes white, refresh, sleep, rail off. The white LED
 * then shows the refresh result: 1 blink = BUSY never moved (NONE), 2 = DONE,
 * 3 = TIMEOUT. The panel is idle for 30 s between cycles.
 *
 * Run it with the ESP32 UART/PB3/RESET/DBG wires unplugged: the ESP32 TX holds
 * PB5 (panel RST) low, which kept the panel in reset during every earlier run.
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

/* n short blinks. */
static void report(uint8_t n)
{
    uint8_t k;

    for (k = 0; k < n; k++) {
        led(1);
        wait_ms(200);
        led(0);
        wait_ms(300);
    }
}

void main(void)
{
    uint8_t st;

    flash_apply_calibration();
    CLKCON = 0x00;
    turn_off_xosc();

    /* Pin mode, explicit: the bootloader leaves these as it finds them. */
    ANALOGA &= (uint8_t)~0x23;
    PALTA   &= (uint8_t)~0x23;
    PALTB   &= (uint8_t)~0x26;
    PALTC   &= (uint8_t)~0x01;
    PALTC   |=  0x0E;

    /* Park the on-die radio off the shared SPI bus. */
    DPS = 0;
    GPIOENABLE = 1;
    PORTR = 0x0B;
    DIRR = 0x15;
    PALTRADIO = 0x00;

    DIRB |= 0x01;             /* white LED output */
    led(0);

    for (;;) {
        pwr_init();
        pwr_on();
        wait_ms(1000);        /* let the panel rail settle before the reset */
        spi_init();
        epd_open();           /* reset, booster, power on, settings */
        st = epd_clear(0xFF, 0xFF);
        epd_sleep();
        pwr_off();

        report(st + 1);       /* 1 = NONE, 2 = DONE, 3 = TIMEOUT */
        wait_ms(30000);
    }
}
