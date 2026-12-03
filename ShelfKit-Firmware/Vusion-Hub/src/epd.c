/**
 * @file epd.c
 * @brief Minimal IL0373 / GDEW026Z39 (152x296 BWR) e-paper driver
 *
 * Init sequence is byte-for-byte the sequence proven on this exact panel
 * on the SES-Imagotag tag, from three independent implementations:
 *   - andrei-tatar/imagotag-hack  firmware/src/display/epd.c  (8051, CC2510 tag)
 *   - angrymew/firmware-cc2510    src/display/epd.c           (identical)
 *   - michaelkamprath/ePaperDriverLib (GDEW026Z39 configuration)
 * See GDEW026Z39-init-reference.md in the repo root for the full notes.
 *
 *   BTST 0x06 = 0x17,0x17,0x17      booster soft start
 *   PON  0x04                        power on, wait BUSY
 *   PSR  0x00 = 0x0F                 LUT from OTP, BWR format
 *   TRES 0x61 = 0x98,0x01,0x28       resolution 152 x 296 (3 bytes)
 *   CDI  0x50 = 0x77                 VCOM and data interval
 *
 * No LUT tables are uploaded (OTP LUT), no PWR/PLL/VCM_DC commands -
 * those belong to other IL0373 panels, not the Z39.
 *
 * Refresh: 0x10 = black/white plane, 0x13 = red plane (5624 bytes each),
 * 0x12 = refresh. Bit value 0 = ink, 1 = white in both planes.
 */

#include "epd.h"
#include "spi.h"
#include "board.h"
#include "shelf_config.h"

/* ── low level ────────────────────────────────────────────────────────── */

static void epd_cmd(uint8_t cmd)
{
    EPD_DC = 0;
    spi_select(SPI_DEV_EPD);
    spi_transfer(cmd);
    spi_deselect(SPI_DEV_EPD);
    EPD_DC = 1;
}

static void epd_data(uint8_t data)
{
    spi_select(SPI_DEV_EPD);
    spi_transfer(data);
    spi_deselect(SPI_DEV_EPD);
}

/* Diagnostic: the UC8151 status byte (command 0x71), clocked back on MISO. Bit 0
 * is BUSY in the demo's reading; the other bits are the controller's own state. */
uint8_t epd_read_status(void)
{
    uint8_t st;

    epd_cmd(0x71);
    spi_select(SPI_DEV_EPD);
    st = spi_transfer(0x00);
    spi_deselect(SPI_DEV_EPD);
    return st;
}

/* libmf's delay() takes microseconds and tops out at ~65 ms per call. */
static void epd_delay_ms(uint16_t ms)
{
    while (ms--)
        delay(1000);
}

/* Send a command that makes the panel busy and wait it out. Polarity-agnostic and
 * bounded, like the boot demo that is proven on this hardware: the idle level is
 * sampled before the command, then BUSY must leave it (up to start_ms) and come
 * back (up to done_ms). An unbounded wait here hangs the whole tag, which then
 * stops acknowledging the image frames that follow BEGIN.
 *
 * The return value says what the panel did, which is the difference between
 * "refreshed" and "never had power" and is logged by the caller:
 *   0 = BUSY never left idle, the panel did not react at all
 *   1 = BUSY pulsed and came back, the command really ran
 *   2 = BUSY stayed asserted, the wait ran out (long refresh, do not power off) */
static uint8_t epd_cmd_wait(uint8_t cmd, uint16_t start_ms, uint16_t done_ms)
{
    uint8_t idle = EPD_BUSY;
    uint16_t t;

    epd_cmd(cmd);
    for (t = start_ms; EPD_BUSY == idle; t--) {
        if (!t)
            return EPD_BUSY_NONE;
        delay(1000);
    }
    for (t = done_ms; EPD_BUSY != idle; t--) {
        if (!t)
            return EPD_BUSY_TIMEOUT;
        delay(1000);
    }
    return EPD_BUSY_DONE;
}

/* ── public API ───────────────────────────────────────────────────────── */

void epd_open(void)
{
    /* Control pins: DC out, RST out, BUSY in. CS (PA1) is set up by
     * spi_init(). NOTE: RST shares PB5 with the UART RX function - the
     * UART must not be enabled while the panel is being driven (the boot
     * demo in main.c therefore does not init UART0). */
    DIRA |= 0x01;                       /* DC on PA0, output */
    DIRB &= (uint8_t)~0x04;             /* BUSY on PB2, input */
    EPD_DC = 1;
#if HUB_EPD_RST_PULSE
    DIRB |= 0x20;                       /* RST on PB5, output */
    EPD_RST = 1;

    /* Hardware reset: 100 ms low, then 100 ms settle */
    EPD_RST = 0;
    epd_delay_ms(100);
    EPD_RST = 1;
    epd_delay_ms(100);
#else
    /* Hub: PB5 is the serial RX, so it is left alone. The panel is reset by
     * power-cycling its rail instead (img_rx.c panel_power_on). */
    epd_delay_ms(100);
#endif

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
    epd_data(0x0D);     /* VCOM to 0V fast - the demo sends this second byte */

    /* Resolution: 152 (wide) x 296 (tall) - the proven 3-byte form */
    epd_cmd(0x61);
    epd_data((uint8_t)EPD_W);           /* 0x98 */
    epd_data((uint8_t)(EPD_H >> 8));    /* 0x01 */
    epd_data((uint8_t)EPD_H);           /* 0x28 */

    /* VCOM and data interval */
    epd_cmd(0x50);
    epd_data(0x77);
}

void epd_stream_begin(uint8_t cmd)
{
    epd_cmd(cmd);
}

void epd_stream_write(const uint8_t __xdata *data, uint8_t len)
{
    spi_select(SPI_DEV_EPD);
    while (len--)
        spi_transfer(*data++);
    spi_deselect(SPI_DEV_EPD);
}

void epd_sleep(void)
{
    epd_cmd(0x50);                          /* VCOM/data interval before power off (demo) */
    epd_data(0xF7);
    (void)epd_cmd_wait(0x02, 500, 2500);    /* power off */
    epd_cmd(0x07);                          /* deep sleep */
    epd_data(0xA5);
}

uint8_t epd_refresh(void)
{
    /* A BWR refresh takes ~15 s at room temperature and distinctly longer when
     * the panel is cold, so the ceiling has to be generous: giving up early is
     * not just a lost wait, the caller would then power the panel off in the
     * middle of the waveform and the glass would keep the old image. 60000 is
     * the largest value the uint16_t parameter can express; libmf's delay() is
     * only roughly calibrated, so treat it as "up to a minute, and bounded". */
    return epd_cmd_wait(0x12, 3000, 60000);     /* display refresh */
}

/* PTL partial window + PTIN, shared by the OTP and the fast window paths. */
static void window_ptl(uint16_t y, uint16_t h)
{
    /* PTL partial window: full width (source banks 0..18), gate rows
     * y..y+h-1, per the GDEW026Z39 spec. GxEPD2 sends PT_SCAN 0x01, but it
     * keeps its controller powered, so its RAM outside the window holds a
     * valid image; this board cuts the rail after every image and the RAM
     * comes up blank, so only the window gates may be scanned. */
    epd_cmd(0x90);
    epd_data(0x00);                            /* HRST[7:3] = 0 */
    epd_data((uint8_t)(EPD_W - 1) | 0x07);     /* HRED[7:3], bank-inclusive */
    epd_data((uint8_t)(y >> 8));               /* VRST[8] */
    epd_data((uint8_t)y);                      /* VRST[7:0] */
    epd_data((uint8_t)((y + h - 1) >> 8));     /* VRED[8] */
    epd_data((uint8_t)(y + h - 1));            /* VRED[7:0] */
    epd_data(0x00);                            /* PT_SCAN: window gates only */
    epd_cmd(0x91);                             /* PTIN partial in */
}

void epd_window_begin(uint16_t y, uint16_t h)
{
    epd_open();
    /* Border floating while the window is driven, so the frame edge is left
     * alone (the partial init of GxEPD2's IL0373 drivers does the same). */
    epd_cmd(0x50);
    epd_data(0xF7);
    window_ptl(y, h);
}

/* ── fast B/W window: register LUTs, no flashing ───────────────────────────
 *
 * Good Display's fast-partial LUTs for the IL0373 2.9" (GxEPD2_290_T5,
 * "partial screen update LUT"): one 6-byte group per LUT, the rest zeros to
 * the 44/42-byte size. REG_EN+BWR in the PSR switch the controller to B/W
 * mode with LUTs from register, so the two planes become OLD and NEW B/W
 * rows and red is not driven at all; at the 100 Hz PLL the 0x20+0x01 frame
 * counts make the drive well under a second. VCOM stays at DC in every
 * group: swinging the common electrode would fade the whole front ITO
 * plane, not just the window. Voltages follow the GDEW026Z39 spec's own
 * register-LUT reference (§4.2-1); the border stays floating as in every
 * window on this board. The bench knobs are the five groups below
 * (levels / frames / repeat) - tune here, not in the upload code. */
static const uint8_t __code lut_fast[5][6] = {
    {0x00, 0x20, 0x01, 0x00, 0x00, 0x01},  /* 0x20 VCOM: DC only */
    {0x00, 0x20, 0x01, 0x00, 0x00, 0x01},  /* 0x21 W2W: leave alone */
    {0x80, 0x20, 0x01, 0x00, 0x00, 0x01},  /* 0x22 B2W: VGL pull */
    {0x40, 0x20, 0x01, 0x00, 0x00, 0x01},  /* 0x23 W2B: VGH pull */
    {0x00, 0x20, 0x01, 0x00, 0x00, 0x01},  /* 0x24 B2B: leave alone */
};

/* command, byte count, data...: the register-LUT reference settings, played
 * by epd_fast_begin() before the LUTs go up */
static const uint8_t __code fast_init[] = {
    0x01, 5, 0x03, 0x00, 0x2B, 0x2B, 0x09,   /* PWR: internal sources (spec §4.2-1) */
    0x00, 2, 0x3F, 0x0D,                     /* PSR: LUTs from register, B/W mode */
    0x30, 1, 0x3A,                           /* PLL: 100 Hz */
    0x82, 1, 0x12,                           /* VCM_DC: -1.0 V */
    /* CDI for B/W mode: VBD 00 floats the border HERE (B/W mode encodes the
     * border differently than BWR mode, where 0xF7 floats it) and DDX[0]=1
     * is the polarity our 0=ink convention needs. With 0xF7's DDX[0]=0 every
     * changed pixel drove backwards and nothing moved - seen on hardware. */
    0x50, 1, 0x17,
    0xFF
};

static void lut_upload(uint8_t cmd, const uint8_t __code *grp)
{
    uint8_t i;

    epd_cmd(cmd);
    for (i = 0; i < 6; i++)
        epd_data(grp[i]);
    i = (cmd == 0x20) ? 38 : 36;             /* pad to the 44/42-byte LUT size */
    while (i--)
        epd_data(0x00);
}

void epd_fast_begin(uint16_t y, uint16_t h)
{
    const uint8_t __code *p = fast_init;

    epd_open();
    while (*p != 0xFF) {
        uint8_t n = p[1];

        epd_cmd(p[0]);
        p += 2;
        while (n--)
            epd_data(*p++);
    }
    lut_upload(0x20, lut_fast[0]);
    lut_upload(0x21, lut_fast[1]);
    lut_upload(0x22, lut_fast[2]);
    lut_upload(0x23, lut_fast[3]);
    lut_upload(0x24, lut_fast[4]);
    window_ptl(y, h);
}

void epd_window_end(void)
{
    epd_cmd(0x92);                             /* PTOUT partial out */
}
