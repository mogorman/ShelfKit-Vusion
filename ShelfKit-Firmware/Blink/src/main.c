/**
 * @file main.c
 * @brief Panel bring-up: clear the e-paper with one fixed fill, blink the result.
 *
 * The panel responds (commands land, BUSY cycles) but does not blank correctly,
 * so we try ONE plane fill per build and walk through them over time. Change
 * TEST_BW / TEST_RED below and reflash:
 *
 *     TEST_BW, TEST_RED
 *       0xFF, 0xFF   what the tag calls "clean white"
 *       0x00, 0x00   fully inverted
 *       0x00, 0xFF   BW inverted, red as-is
 *       0xFF, 0x00   BW as-is, red inverted
 *
 * The clock is the tag's: the 20 MHz FRC slaved to the 32 kHz crystal on PA3/PA4
 * (shelfhw_init's SHELF_WAKE_LPXOSC branch). The bootloader hands over with the
 * FRC slaved to a reference this board never enables, so without this the FRC -
 * and the SPI clock - drifted, and only the top of the panel updated. turn_off_xosc
 * also matters: the bootloader leaves the MCU XOSC driving PA0/PA1 (panel D/C, CS).
 *
 * The white LED is PB0 - not a debug/UART pin - so it reads out while the ESP32
 * debug rig is attached. No radio/UART: PB5 is panel RST and host UART RX here.
 */
#include <ax8052f143.h>
#include <libmf.h>
#include <libmftypes.h>
#include <libmfflash.h>
#include <libmfwtimer.h>
#include "epd.h"
#include "spi.h"
#include "pwr.h"
#include "board.h"

/* The one fill to try. Change these to walk the four combinations. */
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
    uint8_t i;
    uint8_t st;
    uint16_t guard;

    /* 20 MHz FRC slaved to the 32 kHz LPXOSC crystal (PA3/PA4) - the tag's
     * clock, needed so the SPI bitrate is stable and correct. */
    ANALOGA |= 0x18;                 /* enable the PA3/PA4 crystal */
    flash_apply_calibration();
    CLKCON = 0x00;
    FRCOSCREF = 19531;
    FRCOSCKFILT = 2800;
    LPXOSCGM = 0x90;
    PCON = (uint8_t)((PCON & 0x0C) | 0x0C);
    OSCFORCERUN |= 0x08;             /* force the 32 kHz LPX crystal */
    turn_off_xosc();                 /* bootloader leaves XOSC on PA0/PA1 = panel D/C, CS */
    FRCOSCCONFIG = (6 << 3) | CLKSRC_LPXOSC;
    WTCFGB = (1 << 3) | CLKSRC_LPXOSC;
    i = 128;
    OSCCALIB = 0x01;
    IE_5 = 1;
    do {
        guard = 0xFFFF;              /* bounded: proceed if the crystal never answers */
        while (!(OSCCALIB & 0x40) && --guard)
            enter_standby();
        (void)FRCOSCFREQ1;
    } while (--i);
    IE_5 = 0;
    OSCCALIB = 0x00;

    /* Wake-up timers as the tag's shelfhw_init sets them. */
    LPOSCCONFIG = 0x09;
    wtimer0_setclksrc(CLKSRC_LPXOSC, 7);
    wtimer1_setclksrc(CLKSRC_FRCOSC, 7);
    wtimer_init();
    IE = 0x40;

    /* Park the on-die AX5043 off the shared SPI bus (see shelfhw_init). */
    DPS = 0;
    GPIOENABLE = 1;
    PORTR = 0x0B;
    DIRR = 0x15;
    PALTRADIO = 0x00;

    DIRB |= 0x01;                /* white LED output */
    led(0);

    for (;;) {
        /* Hub per-image sequence (img_rx.c): power-cycle the rail to reset the
         * panel (PB5/RST untouched), init, fill + refresh, sleep, rail off. */
        pwr_init();
        pwr_on();
        wait_ms(100);
        spi_init();
        epd_open();
        /* epd_open()'s power-on (0x04) also waits on BUSY; if BUSY lies it
         * returns after ~300 ms, before the booster reaches full VGH/VGL, so the
         * refresh runs weak (partial/fading). Give the booster a fixed settle. */
        wait_ms(1500);
        st = epd_clear(TEST_BW, TEST_RED);    /* planes + 0x12 refresh */
        /* If BUSY (PB2) is misread, epd_clear returns NONE after ~3 s and we
         * would power off mid-refresh, aborting the ~15 s waveform (partial
         * top/edge image). Keep the panel powered long enough regardless. */
        wait_ms(20000);
        epd_sleep();
        pwr_off();
        blink(st);                            /* 1 NONE, 2 DONE, 3 TIMEOUT */
        wait_ms(3000);
    }
}
