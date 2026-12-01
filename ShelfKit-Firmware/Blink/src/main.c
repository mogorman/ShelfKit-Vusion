/**
 * @file main.c
 * @brief Panel bring-up: clear the e-paper, blink the result on the white LED.
 *
 * Each loop clears the panel (both planes 0xFF + 0x12 refresh) with the tag's
 * power-on/init/refresh/sleep sequence, then blinks the refresh result: 1 = BUSY
 * never moved (panel did not react), 2 = refreshed, 3 = BUSY stuck active.
 *
 * The AX8052 bootloader forces the MCU's XOSC onto PA0/PA1 (the panel D/C and
 * chip select) every reset, so turn_off_xosc() must run before the panel is
 * touched or every command is corrupted. The white LED is PB0 - not a
 * debug/UART pin - so it is a reliable readout while the ESP32 rig is attached.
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

void main(void)
{
    uint8_t k;
    uint8_t st;

    flash_apply_calibration();   /* FRC to its factory ~20 MHz trim */
    CLKCON = 0x00;               /* CPU on FRC, no prescaler */

    /* The AX8052 bootloader forces the MCU's fast XOSC on (OSCFORCERUN bit 2) on
     * every reset, and that oscillator drives PA0/PA1 - which on this board are
     * the panel's D/C and chip select. Left running it corrupts every panel
     * command (no BUSY, glass stays black). The tag calls turn_off_xosc() too. */
    turn_off_xosc();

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
        st = clear_panel(0xFF, 0xFF);
        /* Report the refresh result on the white LED: (st+1) blinks.
         *   1 blink  = EPD_BUSY_NONE    - panel never reacted
         *   2 blinks = EPD_BUSY_DONE    - the refresh really ran
         *   3 blinks = EPD_BUSY_TIMEOUT - BUSY stayed active until the ceiling */
        for (k = 0; k <= st; k++) {
            led(1);
            wait_ms(200);
            led(0);
            wait_ms(400);
        }
        wait_ms(1500);
    }
}
