/**
 * @file main.c
 * @brief Panel bring-up: sweep the four plane fills, blink which one gives white.
 *
 * A clear is landing BLACK instead of white, so this sweeps the four BW/RED plane
 * combinations and, after each, blinks the combo number (1..4) then the refresh
 * result. Watch which combo turns the glass white; that is the correct blank.
 *
 * The white LED is PB0 - NOT one of the debug/UART pins (blue=PB7 and green=PB6
 * are the debug CLK/DATA) - so it is a reliable readout even while the ESP32
 * debug rig is attached.
 *
 * No radio and no UART here: PB5 is both the panel RST and the host UART RX on
 * this board, so the UART must stay off for the reset to reach the panel.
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

static void led(int on)
{
    if (on)
        PORTB |= 0x01;              /* white LED, PB0, active high */
    else
        PORTB &= (uint8_t)~0x01;
}

/* One blank attempt with the given plane bytes, exactly as the tag does it in
 * img_rx.c + epd.c. Returns the refresh result: 0 = NONE (BUSY never left idle),
 * 1 = DONE, 2 = TIMEOUT (BUSY stayed active until the ceiling). */
static uint8_t clear_panel(uint8_t bw, uint8_t red)
{
    uint8_t st;

    pwr_init();                      /* PA5 output, driven off */
    pwr_on();                        /* rail on (low) */
    wait_ms(100);                    /* let the rail ramp before the reset */
    spi_init();
    epd_open();                      /* RST pulse + IL0373 init + power on */
    st = epd_clear(bw, red);         /* both planes + 0x12 refresh */
    epd_sleep();                     /* power off + deep sleep */
    pwr_off();                       /* rail off */
    return st;
}

/* Plane fills to try. A clear that is landing BLACK instead of white means the
 * black/white or red plane polarity is not what the tag images assume, so sweep
 * the four combinations and see which one gives a white screen. */
static const uint8_t combos[4][2] = {
    {0xFF, 0xFF},   /* what the tag calls "clean white" */
    {0x00, 0x00},   /* fully inverted */
    {0x00, 0xFF},   /* BW inverted, red as-is */
    {0xFF, 0x00},   /* BW as-is, red inverted */
};

void main(void)
{
    uint8_t n;
    uint8_t k;
    uint8_t st;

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

    DIRB |= 0x01;                /* white LED output */
    led(0);

    for (;;) {
        for (n = 0; n < 4; n++) {
            st = clear_panel(combos[n][0], combos[n][1]);
            /* First group: which combo (n+1 blinks, 1..4).
             * Then a pause, then the result (st+1 blinks): 1 = NONE, 2 = DONE,
             * 3 = TIMEOUT. Watch which combo turns the glass white. */
            for (k = 0; k <= n; k++) {
                led(1);
                wait_ms(200);
                led(0);
                wait_ms(300);
            }
            wait_ms(1200);
            for (k = 0; k <= st; k++) {
                led(1);
                wait_ms(200);
                led(0);
                wait_ms(300);
            }
            wait_ms(3000);      /* long pause to look at the panel */
        }
    }
}
