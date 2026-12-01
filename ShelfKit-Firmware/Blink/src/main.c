/**
 * @file main.c
 * @brief Panel bring-up: clear the e-paper, then blink the result on the white LED.
 *
 * The white LED is PB0 - NOT one of the debug/UART pins (blue=PB7 and green=PB6
 * are the debug CLK/DATA) - so it is a reliable readout even while the ESP32
 * debug rig is attached. Each loop clears the panel (both planes white + 0x12
 * refresh) with the tag's proven power-on/init/refresh/sleep sequence from
 * img_rx.c + epd.c, then blinks the refresh result: 1 = BUSY never moved (panel
 * did not react), 2 = refreshed, 3 = BUSY stuck active until the ceiling.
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

/* One blank update, exactly as the tag does it in img_rx.c + epd.c. Returns the
 * refresh result: 0 = NONE (BUSY never left idle), 1 = DONE, 2 = TIMEOUT (BUSY
 * stayed active until the ceiling). */
static uint8_t clear_panel(void)
{
    uint8_t st;

    pwr_init();                      /* PA5 output, driven off */
    pwr_on();                        /* rail on (low) */
    wait_ms(100);                    /* let the rail ramp before the reset */
    spi_init();
    epd_open();                      /* RST pulse + IL0373 init + power on */
    st = epd_clear(0xFF, 0xFF);      /* both planes white + 0x12 refresh */
    epd_sleep();                     /* power off + deep sleep */
    pwr_off();                       /* rail off */
    return st;
}

void main(void)
{
    uint8_t st;
    uint8_t k;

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
        st = clear_panel();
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
