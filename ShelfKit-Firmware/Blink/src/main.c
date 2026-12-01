/**
 * @file main.c
 * @brief Panel bring-up: blink the white LED, blank the e-paper every ~3 s.
 *
 * The white LED is PB0 - NOT one of the debug/UART pins (blue=PB7 and green=PB6
 * are the debug CLK/DATA) - so it shows the app is running even while the ESP32
 * debug rig is attached. Every ~3 s the panel is cleared (both planes white +
 * 0x12 refresh) with the tag's proven power-on/init/refresh/sleep sequence from
 * img_rx.c + epd.c.
 *
 * No radio and no UART here: PB5 is both the panel RST and the host UART RX on
 * this board, so the UART must stay off for the reset to reach the panel.
 *
 * Note the clear itself takes several seconds (the panel refresh), so the real
 * interval between clears is the ~3 s blink gap plus one refresh.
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

/* One blank update, exactly as the tag does it in img_rx.c + epd.c. */
static void clear_panel(void)
{
    pwr_init();                      /* PA5 output, driven off */
    pwr_on();                        /* rail on (low) */
    wait_ms(100);                    /* let the rail ramp before the reset */
    spi_init();
    epd_open();                      /* RST pulse + IL0373 init + power on */
    (void)epd_clear(0xFF, 0xFF);     /* both planes white + 0x12 refresh */
    epd_sleep();                     /* power off + deep sleep */
    pwr_off();                       /* rail off */
}

void main(void)
{
    uint8_t i;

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
        /* ~3 s of white-LED blinking so the app is visibly alive ... */
        for (i = 0; i < 6; i++) {
            led(1);
            wait_ms(250);
            led(0);
            wait_ms(250);
        }
        /* ... then blank the panel. */
        clear_panel();
    }
}
