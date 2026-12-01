/**
 * @file main.c
 * @brief Panel bring-up: init once, then sweep the four plane fills to find white.
 *
 * The refresh runs (commands land, BUSY cycles) but the glass stays black, so the
 * black/white or red plane polarity is not what we assume. This keeps the panel
 * initialised and powered (no per-cycle reset/sleep, which was flaky) and cycles
 * the four BW/RED fills, blinking the combo number (1..4) then the refresh result.
 * Whichever combo turns the glass white is the correct blank.
 *
 * Why turn_off_xosc(): the AX8052 bootloader enables the MCU fast XOSC
 * (OSCFORCERUN bit 2) on every reset; it drives PA0/PA1, this board's panel D/C
 * and chip select. Left on, it corrupts every panel command. The tag disables it.
 *
 * The white LED is PB0 - not a debug/UART pin - so it reads out while the ESP32
 * debug rig is attached. No radio/UART: PB5 is panel RST and host UART RX here.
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

/* Blink a small count, then leave the LED off. */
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

/* Plane fills to try: which one gives a white screen. */
static const uint8_t combos[4][2] = {
    {0xFF, 0xFF},   /* what the tag calls "clean white" */
    {0x00, 0x00},   /* fully inverted */
    {0x00, 0xFF},   /* BW inverted, red as-is */
    {0xFF, 0x00},   /* BW as-is, red inverted */
};

void main(void)
{
    uint8_t n;
    uint8_t st;

    flash_apply_calibration();   /* FRC to its factory ~20 MHz trim */
    CLKCON = 0x00;               /* CPU on FRC, no prescaler */

    /* The bootloader hands over with FRCOSCCONFIG slaved to the 32 kHz LPOSC
     * reference, but Blink never enables that crystal (ANALOGA). Left alone the
     * FRC's loop chases a dead reference and drifts, so the SPI clock drifts mid
     * transfer and only the top of the panel updates. Free-run on the factory
     * trim instead (this is shelfhw_init()'s no-crystal branch). */
    FRCOSCCONFIG = CLKSRC_FRCOSC;

    turn_off_xosc();             /* bootloader leaves XOSC on PA0/PA1 = panel D/C, CS */

    /* Park the on-die AX5043 off the shared SPI bus (see shelfhw_init). */
    DPS = 0;
    GPIOENABLE = 1;
    PORTR = 0x0B;
    DIRR = 0x15;
    PALTRADIO = 0x00;

    DIRB |= 0x01;                /* white LED output */
    led(0);

    /* Bring the panel up once and keep it powered for the whole sweep. */
    pwr_init();
    pwr_on();
    wait_ms(100);
    spi_init();
    epd_open();

    for (;;) {
        for (n = 0; n < 4; n++) {
            st = epd_clear(combos[n][0], combos[n][1]);   /* planes + 0x12 refresh */
            blink(n);                                     /* combo number 1..4 */
            wait_ms(1000);
            blink(st);                                    /* result: 1 NONE, 2 DONE, 3 TIMEOUT */
            wait_ms(3000);                                /* look at the glass */
        }
    }
}
