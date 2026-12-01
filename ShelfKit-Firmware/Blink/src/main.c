/**
 * @file main.c
 * @brief Panel bring-up: settle the e-paper fully red, then black, then blank.
 *
 * The panel is driven but stays dark and never clears, so the blue LED now
 * reports the result of each refresh (serial is unplugged, so the LED is the
 * only output):
 *
 *   1 blink  = EPD_BUSY_NONE    - the panel never reacted (no power/reset/wiring)
 *   2 blinks = EPD_BUSY_DONE    - the refresh really ran
 *   3 blinks = EPD_BUSY_TIMEOUT - BUSY was still active when the wait expired
 *
 * Sequence, looping: clear then flash red several times (completely red), clear
 * then flash black several times (completely black), then flash blank several
 * times (completely blank). Each refresh runs a hard power-on reset:
 * RST low, rail (PA5/U4) off ~1 s, rail on with RST still held, RST released,
 * settle, epd_open() (init + power on), fill + refresh, power off, rail off.
 *
 * No radio and no UART here: PB5 is both the panel RST and the host UART RX on
 * this board, so the UART lines must be off (or the ESP32 replugged) for the
 * reset to reach the panel.
 */
#include <ax8052f143.h>
#include <libmftypes.h>
#include <libmfflash.h>
#include "epd.h"
#include "spi.h"
#include "pwr.h"
#include "board.h"

#define REPEATS  3u      /* extra full refreshes per colour after the clear */

static void wait_ms(uint16_t ms)
{
    while (ms--)
        delay(1000);      /* libmf delay(): ~1 ms at the ~20 MHz FRC */
}

static void led(int on)
{
    if (on)
        PORTB |= 0x80;
    else
        PORTB &= (uint8_t)~0x80;
}

/* Report an EPD_BUSY_* code as (code+1) short blinks, then a pause. */
static void led_code(uint8_t code)
{
    uint8_t k;

    for (k = 0; k <= code; k++) {
        led(1);
        wait_ms(150);
        led(0);
        wait_ms(250);
    }
    wait_ms(800);
}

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
    for (i = 0; i < 150; i++)
        delay(1000);
}

static void draw(uint8_t bw, uint8_t red)
{
    uint8_t st;

    hard_reset();
    spi_init();
    epd_open();                      /* RST pulse + IL0373 init + power on */
    st = epd_clear(bw, red);         /* both planes + 0x12 refresh, waits BUSY */
    epd_sleep();                     /* power off + deep sleep */
    pwr_off();                       /* rail off */
    led_code(st);
}

void main(void)
{
    uint16_t i;

    flash_apply_calibration();   /* FRC to its factory ~20 MHz trim */
    CLKCON = 0x00;               /* CPU on FRC, no prescaler */

    /* Park the on-die AX5043 off the shared SPI bus. The panel, flash, NFC and
     * radio share one SPI master; shelfhw_init() drives the radio's chip select
     * (PR0) high and makes it an output, but Blink has no shelfhw_init, so
     * without this the radio select floats and the AX5043 answers on the shared
     * MISO, corrupting every panel command (the panel then never pulls BUSY). */
    DPS = 0;
    GPIOENABLE = 1;
    PORTR = 0x0B;                /* radio CS / selects idle high */
    DIRR = 0x15;
    PALTRADIO = 0x00;            /* pass-through, as axradio_setup_pincfg1() */

    DIRB |= 0x80;                /* blue LED output */
    led(0);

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
