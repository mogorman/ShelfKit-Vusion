/**
 * @file gdew026z39.h
 * @brief Europa's panel: Good Display GDEW026Z39, 2.6" BWR, 152 x 296, IL0373 controller
 *
 * Included twice: by epd.h for the size, and by epd.c (EPD_PANEL_CODE) for the sequences.
 * What a panel file must define is listed in epd.h.
 */
#ifndef PANEL_GDEW026Z39_H
#define PANEL_GDEW026Z39_H

#define EPD_W   152     /* portrait: 152 wide ...            */
#define EPD_H   296     /* ... x 296 tall (rotated 296x152)  */
#define EPD_OUT(b) (b)  /* 0 = ink, as the server sends it   */
#define EPD_HAS_PARTIAL 1
#define EPD_PARTIAL_PRESETS 2   /* 0 = clean, 1 = fast (more ghosting) */

#endif

#ifdef EPD_PANEL_CODE

/* ── partial refresh ──────────────────────────────────────────────────────
 * The controller in black/white mode with our own waveforms: 0x10 takes the picture on the
 * glass, 0x13 the new one, and each pixel gets the table of its change (0x21 stays white,
 * 0x22 black to white, 0x23 white to black, 0x24 stays black). What stays gets no voltage, so
 * red ink survives: it is white in both pictures.
 *
 * Table format, measured on this panel (BUSY time against each byte; the datasheet leaves it
 * out, and it is NOT the one of the black/white GDEW026T0):
 *   [n, levels, tA, tB, nAB, tC, tD, nCD]   time = n * ((tA+tB)*nAB + (tC+tD)*nCD) * 6.2 ms
 * levels has 2 bits a phase, A in the top ones: 00 nothing, 01 to black, 10 to white.
 * Clean: four quick flips, then 120 frames to the new colour, 1.75 s. Of eight waveforms tried
 * it left the cleanest white and the least red in the black, also after 12 updates.
 * Fast: 80 frames to black, 80 back to the target, 1.0 s; faster, but the test showed
 * clearly more ghosting after repeated updates.
 * See Documentation/partial-refresh.md. */
#define LUT_BYTES   8
static const uint8_t __code part_times[EPD_PARTIAL_PRESETS][LUT_BYTES] = {
    { 1, 0, 20, 20, 4, 0, 120, 1 },     /* clean */
    { 1, 0, 80, 80, 1, 0,   0, 0 },     /* fast */
};
static const uint8_t __code part_levels[5] = { 0x00, 0x00, 0x62, 0x91, 0x00 };   /* 0x20..0x24 */
static uint8_t __xdata lut_t, lut_i;

static void panel_partial_luts(void)
{
    for (lut_t = 0; lut_t < 5; lut_t++) {
        epd_cmd((uint8_t)(0x20 + lut_t));
        for (lut_i = 0; lut_i < (lut_t ? 42 : 44); lut_i++) {
#ifdef SHELF_GREY_TEST
            if (epd_partial == 2) {
                if (lut_i == 0)
                    epd_data(epd_wave[11]);
                else if (lut_i == 1)        /* 0x22: 0 then 1, 0x23: 1 then 0, 0x24: both 0 */
                    epd_data(lut_t < 2 ? 0x00 : epd_wave[4 + lut_t]);
                else
                    epd_data(lut_i < LUT_BYTES ? epd_wave[lut_i - 2] : 0x00);
                continue;
            }
#endif
            if (lut_i == 1)
                epd_data(part_levels[lut_t]);
            else
                epd_data(lut_i < LUT_BYTES ? part_times[epd_partial_preset][lut_i] : 0x00);
        }
    }
}

static void panel_partial_init(void)
{
    epd_cmd(0x01);                      /* source voltages: +/-11 V, red 3 V */
    epd_data(0x03);
    epd_data(0x00);
#ifdef SHELF_GREY_TEST
    lut_i = epd_partial == 2 ? epd_wave[9] : 0x2B;
    epd_data(lut_i);
    epd_data(lut_i);
#else
    epd_data(0x2B);
    epd_data(0x2B);
#endif
    epd_data(0x03);
    epd_cmd(0x06);
    epd_data(0x17);
    epd_data(0x17);
    epd_data(0x17);
    (void)epd_cmd_wait(0x04, 300, 2500);
    epd_cmd(0x00);                      /* waveforms from registers, black/white */
    epd_data(0xBF);
    epd_cmd(0x30);                      /* frame rate */
    epd_data(0x3A);
    epd_cmd(0x61);
    epd_data((uint8_t)EPD_W);
    epd_data((uint8_t)(EPD_H >> 8));
    epd_data((uint8_t)EPD_H);
    epd_cmd(0x82);                      /* VCOM -1.0 V */
#ifdef SHELF_GREY_TEST
    epd_data(epd_partial == 2 ? epd_wave[10] : 0x12);
#else
    epd_data(0x12);
#endif
    epd_cmd(0x50);                      /* border floating: it stays as it is */
    epd_data(0x17);
}

static inline void panel_init(void)
{
    if (epd_partial) {
        panel_partial_init();
        return;
    }

    /* Booster soft start */
    epd_cmd(0x06);
    epd_data(0x17);
    epd_data(0x17);
    epd_data(0x17);

    /* Power on, then wait for the booster */
    (void)epd_cmd_wait(0x04, 300, 2500);

    /* Panel setting: LUT from OTP, BWR format */
    epd_cmd(0x00);
    epd_data(0x0F);

    /* Resolution: 152 (wide) x 296 (tall) - the proven 3-byte form */
    epd_cmd(0x61);
    epd_data((uint8_t)EPD_W);           /* 0x98 */
    epd_data((uint8_t)(EPD_H >> 8));    /* 0x01 */
    epd_data((uint8_t)EPD_H);           /* 0x28 */

    /* VCOM and data interval */
    epd_cmd(0x50);
    epd_data(0x77);
}

/* Just before the refresh command: the level BUSY has while the panel is idle. */
static inline uint8_t panel_before_refresh(void)
{
    if (epd_partial)
        panel_partial_luts();
    return EPD_BUSY;
}

#endif /* EPD_PANEL_CODE */
