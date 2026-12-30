/**
 * @file img_rx.c
 * @brief Image receiver, see img_rx.h
 *
 * The panel controller is the frame buffer: BEGIN powers the panel rail, resets the
 * panel and selects the black/white plane, every CHUNK is shifted out as it arrives,
 * and END refreshes. The hub ACKs each frame before this code runs, so BEGIN (panel
 * reset) and END (refresh, ~15 s) block the main loop; the host waits for them.
 *
 * END logs what the panel did: "img done busy=1 14.6s" means the IL0373 really ran a
 * refresh waveform. busy=0 means it never reacted (no supply, no reset pulse), busy=2
 * means the waveform was still running when the wait ran out - in that last case the
 * panel is deliberately left powered instead of being put to sleep mid-refresh.
 */

#include <libmf.h>
#include <libmfcrc.h>
#include <libmfwtimer.h>
#include "epd.h"
#include "flash.h"
#include "fw_rx.h"
#include "pwr.h"
#include "shelf_config.h"
#include "rail.h"
#include "shelfhw.h"
#include "shelfmsg.h"
#include "spi.h"
#include "img_rx.h"
#include "eco_rx.h"
#include "scratch.h"
#include "tagkey.h"

/* The hub can be busy with another tag's poll or a retry for a few seconds, so a
 * short gap is normal mid-transfer. 10 s aborted a half-sent image when the link
 * hiccuped; 30 s still gives up on a link that has really gone away. */
#define IMG_TIMEOUT_TICKS   (30u * SHELFHW_TICKS_PER_S)

static uint8_t __xdata active;
static uint8_t __xdata plane;
static uint16_t __xdata expect;        /* next offset in the current plane */
static uint16_t __xdata last_rx;      /* low 16 bits of wtimer0: wraps after 102 s, the timeout is 10 s */

static uint8_t __xdata dbg_chunks;
static uint16_t __xdata zgot;          /* compressed bytes of this plane received in order */

/* The refresh runs from a 100 ms timer instead of a blocking wait: while the waveform
 * runs (12-15 s) the radio is parked and the MCU sleeps between ticks. The panel alone
 * draws ~8 mA; the receiver (10 mA) and a spinning MCU (4 mA) used to triple that. */
#define REFRESH_TICK        SHELFHW_MS_TO_TICKS(100)
#define REFRESH_START_N     30      /* 3 s for BUSY to leave idle */
#define REFRESH_DONE_N      600     /* 60 s for the waveform: cold panels are slow */
#define REFRESH_SAG_N       50      /* 5 s into the waveform: the supply sag is sampled */
static uint8_t __xdata refreshing;
static uint8_t __xdata r_seen;      /* BUSY has left idle */
static uint8_t __xdata r_parked;
static uint8_t __xdata panel_up;    /* rail on / panel not yet in deep sleep */
static uint16_t __xdata r_n;
static uint16_t __xdata r_t0;
static uint16_t __xdata r_dt;
static struct wtimer_desc __xdata refresh_timer;
static uint32_t __xdata panel_ticks;    /* time spent in refresh waveforms, for the power estimate */
static uint8_t __xdata last_st = 0xFF;  /* the last refresh, for the extended poll */
static uint16_t __xdata last_ds;
uint8_t __xdata img_report;

/* What the glass shows, as the checksums of its two planes, so a partial refresh is only done
 * over the picture it was made for (SM_IMG_PARTIAL). Unknown after a reset, while a waveform
 * runs, after one that did not finish and under the code of a binding. */
static uint8_t __xdata glass_ok;
static uint16_t __xdata glass_bw, glass_red;
static uint8_t __xdata next_ok;         /* next_* are on the glass once this refresh is done */
static uint16_t __xdata next_bw, next_red;
static uint16_t __xdata part_red;       /* the red plane the server thinks is there */

static void panel_off(void)
{
    /* The MCU sleeps between the refresh ticks (and between polls), and Sleep resets the
     * SPI master: without this the first byte of POF waited for a transfer-done flag that
     * never came. The tag hung right after showing an image, at full CPU current with the
     * panel still powered, and never polled again (1.1.0-47, every tag that got a push). */
    spi_init();
    epd_sleep();                /* POF, then deep sleep */
    if (!fw_rx_active() && !fw_dump_active())
        pwr_off();              /* cut the rail: nothing leaks into the idle panel */
    panel_up = 0;
}

static void abort_transfer(void)
{
    active = 0;
    /* an abandoned or incomplete transfer used to leave the panel powered (booster on)
     * until the next image */
    if (panel_up && !refreshing)
        panel_off();
}

/* The panel is not on the always-on rail: transistor U4 (PA5, see pwr.h) gates
 * it, and the boot demo that is proven on this board drives that line on before
 * it touches the panel. The tag firmware used to leave PA5 floating, so the
 * IL0373 received a full init sequence and a complete frame with no supply
 * behind it and the refresh did nothing at all. */
static void panel_power_on(void)
{
    uint8_t i;
    uint8_t was_on = pwr_is_on();

    pwr_on();
    if (!was_on) {
        for (i = 0; i < 100; i++)   /* let the rail ramp before the reset pulse */
            delay(1000);
    }
}

static void on_begin(void)
{
    if (refreshing)
        return;                 /* the panel is busy with the last image */
    log_puts(epd_partial ? "img begin partial\r\n" : "img begin\r\n");
    next_ok = 0;
    epd_crc = 0xFFFF;
    /* Green = "an image is starting". One short flash: the white LED used to be
     * held on for the whole transfer (minutes), which warmed the panel and
     * showed up on the frame. */
    shelfhw_led_pulse(SHELFHW_LED_GREEN, SHELFHW_LED_PULSE_MS);
    panel_power_on();
    panel_up = 1;
    spi_init();
    dbg_chunks = 0;
    epd_open();
    epd_stream_begin(0x10);
    plane = SM_PLANE_BW;
    expect = 0;
    zgot = 0;
    active = 1;
    tk_img_start();
    log_puts("img panel open\r\n");
}

/* Internal RAM is nearly full on the tag: the message and the working values live in XRAM */
static const uint8_t __xdata * __xdata msg;
static uint8_t __xdata msg_len;
static uint8_t __xdata n;
static uint16_t __xdata off;

/* Move on to the red plane: only valid once the black/white one is complete */
static uint8_t to_plane(void)
{
    if (msg[1] == plane)
        return 1;
    if (plane != SM_PLANE_BW || msg[1] != SM_PLANE_RED || expect != EPD_PLANE_BYTES)
        return 0;
    epd_stream_begin(0x13);
    next_bw = epd_crc;
    epd_crc = 0xFFFF;
    plane = SM_PLANE_RED;
    expect = 0;
    zgot = 0;
    return 1;
}

/* A piece of a compressed plane: collected in eco_buf, decoded at ZEND */
static void on_zchunk(void)
{
    if (!active || !to_plane() || expect)
        return;
    n = (uint8_t)(msg_len - SM_IMG_HDR);
    off = (uint16_t)msg[2] | ((uint16_t)msg[3] << 8);
    if (off != zgot || off + n > SM_ECO_MAX)
        return;                         /* a repeat (lost ACK), a gap, or too big */
    for (off = 0; off < n; off++)
        eco_buf[zgot + off] = msg[SM_IMG_HDR + off];
    zgot += n;
}

static void on_zend(void)
{
    if (!active || !to_plane() || expect)
        return;
    eco_len = (uint16_t)msg[2] | ((uint16_t)msg[3] << 8);
    if (eco_len != zgot) {
        log_puts("img zplane short\r\n");
        return;
    }
    r_t0 = (uint16_t)wtimer0_curtime();
    tk_img_add();                       /* ZEND, then the file it ends: while the hub waits */
    if (tk_locked())
        for (off = 0; off < eco_len; off += n) {
            n = (uint8_t)((eco_len - off > 128u) ? 128u : (eco_len - off));
            sk_p = eco_buf + off;
            sk_n = n;
            sk_mac_add();
        }
    if (eco_decode()) {
        expect = EPD_PLANE_BYTES;       /* the whole plane went to the panel */
        r_dt = (uint16_t)((uint16_t)wtimer0_curtime() - r_t0);
        log_puts("img zplane ");
        log_dec(eco_len);
        log_puts("B ");
        log_dec((uint16_t)(r_dt / SHELFHW_TICKS_PER_S));     /* 16-bit maths only: */
        log_putc('.');                                       /* see refresh_done() */
        log_dec((uint16_t)(((uint16_t)(r_dt % SHELFHW_TICKS_PER_S)) * 10u / SHELFHW_TICKS_PER_S));
        log_puts("s\r\n");
    } else {
        log_puts("img zplane bad\r\n");
    }
    zgot = 0;
}

static void on_chunk(void)
{
    n = (uint8_t)(msg_len - SM_IMG_HDR);
    off = (uint16_t)msg[2] | ((uint16_t)msg[3] << 8);
    if (dbg_chunks < 3) {
        dbg_chunks++;
        log_puts("chunk plane=");
        log_dec(msg[1]);
        log_puts(" off=");
        log_dec(off);
        log_puts(" n=");
        log_dec(n);
        log_puts(" active=");
        log_dec(active);
        log_nl();
    }
    if (!active || n == 0)
        return;

    if (!to_plane())
        return;

    /* A repeat of an earlier chunk (lost ACK) or a gap: ignore, END will tell */
    if (off != expect || expect + n > EPD_PLANE_BYTES)
        return;

    epd_stream_write(msg + SM_IMG_HDR, n);
    expect += n;
    tk_img_add();
}

/* The waveform is over (or never started): report it, and power the panel down only
 * once it says it is finished - cutting the rail (or sending POF) in the middle of a
 * waveform leaves the old image on the glass. A panel still busy is left powered;
 * img_rx_idle() puts it to sleep at a later poll. */
static void refresh_done(uint8_t st)
{
    r_dt = (uint16_t)((uint16_t)wtimer0_curtime() - r_t0);
    panel_ticks += r_dt;
    log_puts("img done busy=");
    log_dec(st);
    log_puts(" ");
    log_dec((uint16_t)(r_dt / SHELFHW_TICKS_PER_S));
    log_putc('.');
    log_dec((uint16_t)(((uint16_t)(r_dt % SHELFHW_TICKS_PER_S)) * 10u / SHELFHW_TICKS_PER_S));
    log_puts("s\r\n");
    last_st = st;
    last_ds = (uint16_t)(r_dt / (SHELFHW_TICKS_PER_S / 10u));
    refreshing = 0;
    if (st == EPD_BUSY_DONE) {
        glass_ok = next_ok;
        glass_bw = next_bw;
        glass_red = next_red;
        panel_off();
    } else if (epd_partial) {
        img_report = 1;                 /* the server sends the whole picture */
    }
}

static void refresh_cb(struct wtimer_desc __xdata *desc)
{
    if (!r_parked) {
        /* the radio is parked from here, not from the END callback: the acknowledgement
         * of END must have left before the receiver goes to deep sleep */
        r_parked = 1;
        tag_radio_park();
    }
    if (!r_seen) {
        if (epd_busy_active()) {
            r_seen = 1;
            r_n = 0;
        } else if (++r_n >= REFRESH_START_N) {
            refresh_done(EPD_BUSY_NONE);
            return;
        }
    } else if (!epd_busy_active()) {
        refresh_done(EPD_BUSY_DONE);
        return;
    } else if (++r_n == REFRESH_SAG_N) {
        /* the battery under the panel's booster, the heaviest load that lasts seconds */
        shelf_epd_sag = shelf_vdd_sag();
    } else if (r_n >= REFRESH_DONE_N) {
        refresh_done(EPD_BUSY_TIMEOUT);
        return;
    }
    desc->time += REFRESH_TICK;
    wtimer0_addabsolute(desc);
}

static void refresh_start(void)
{
    log_puts("img refresh\r\n");
    r_t0 = (uint16_t)wtimer0_curtime();
    r_seen = 0;
    r_n = 0;
    r_parked = 0;
    glass_ok = 0;
    refreshing = 1;
    epd_refresh_begin();
    refresh_timer.handler = refresh_cb;
    refresh_timer.time = REFRESH_TICK;
    wtimer0_addrelative(&refresh_timer);
}

static void on_end(void)
{
    if (active && plane == SM_PLANE_RED && expect == EPD_PLANE_BYTES) {
        next_red = epd_crc;
        if (!tk_img_ok()) {
            last_st = SM_IMG_ST_BROKEN;     /* not the picture our server sent */
            last_ds = 0;
        } else if (epd_partial == 1 && (!glass_ok || next_bw != glass_bw || part_red != glass_red)) {
            log_puts("img partial: not over this picture\r\n");
            last_st = SM_IMG_ST_BASE;
            last_ds = 0;
            img_report = 1;
        } else {
            if (epd_partial == 1) {     /* plane 1 was the new black/white one */
                next_bw = next_red;
                next_red = part_red;
            }
            next_ok = epd_partial != 2;     /* greys have no checksum: the next one is a full refresh */
            refresh_start();
        }
    } else {
        log_puts("img incomplete, plane=");
        log_dec(plane);
        log_puts(" at=");
        log_dec(expect);
        log_nl();
    }
    abort_transfer();
}

/* ── the code of a binding (tagkey.c), as four big seven-segment digits ── */

#define CODE_ROW    (EPD_W / 8u)            /* bytes a row */
#define CODE_CELL   ((CODE_ROW - 1u) / 4u)  /* a digit and the gap after it */
#define CODE_H      64u
#define CODE_BAR    7u                      /* rows of a horizontal bar */
#define CODE_TOP    ((EPD_H - CODE_H) / 2u)
#define code_row    (scratch.misc.nfc_buf)

/* bit 0 = a (top), 1 = b, 2 = c, 3 = d (bottom), 4 = e, 5 = f, 6 = g (middle) */
static const uint8_t __code seven[10] = {
    0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F
};
static uint16_t __xdata c_y;
static uint8_t __xdata c_d, c_bits, c_on;

static void code_line(void)
{
    uint8_t i, at;

    for (i = 0; i < CODE_ROW; i++)
        code_row[i] = 0xFF;                 /* 1 = white */
    if (c_y < CODE_TOP || c_y >= CODE_TOP + CODE_H)
        return;
    i = (uint8_t)(c_y - CODE_TOP);
    if (i < CODE_BAR)
        c_on = 0x01;
    else if (i >= CODE_H - CODE_BAR)
        c_on = 0x08;
    else if (i >= (CODE_H - CODE_BAR) / 2u && i < (CODE_H + CODE_BAR) / 2u)
        c_on = 0x40;
    else
        c_on = 0;
    for (c_d = 0; c_d < 4; c_d++) {
        c_bits = seven[tk_code[c_d]];
        at = (uint8_t)(1u + c_d * CODE_CELL);
        if (c_bits & c_on)
            for (i = 0; i < CODE_CELL - 1u; i++)
                code_row[at + i] = 0x00;
        i = (c_y < CODE_TOP + CODE_H / 2u) ? 0x20 : 0x10;
        if (c_bits & i)
            code_row[at] &= 0x0F;           /* f / e: the left 4 pixels */
        i = (c_y < CODE_TOP + CODE_H / 2u) ? 0x02 : 0x04;
        if (c_bits & i)
            code_row[at + CODE_CELL - 2u] &= 0xF0;
    }
}

void img_show_code(void)
{
    if (refreshing)
        return;
    epd_partial = 0;
    on_begin();
    for (c_y = 0; c_y < EPD_H; c_y++) {
        code_line();
        epd_stream_write(code_row, (uint8_t)CODE_ROW);
    }
    epd_stream_begin(0x13);
    for (c_d = 0; c_d < CODE_ROW; c_d++)
        code_row[c_d] = 0xFF;
    for (c_y = 0; c_y < EPD_H; c_y++)
        epd_stream_write(code_row, (uint8_t)CODE_ROW);
    refresh_start();
    active = 0;
}

uint8_t img_rx_data(const uint8_t __xdata *payload, uint8_t len)
{
    if (len < 1)
        return 0;
    msg = payload;
    msg_len = len;

    switch (payload[0]) {
    case SM_OP_IMG_BEGIN:
        if (refreshing)
            break;                      /* the panel is busy with the last image */
        epd_partial = 0;
        epd_partial_preset = 0;
#ifdef EPD_HAS_PARTIAL
        if (len == SM_IMG_PARTIAL_LEN && payload[1] == SM_IMG_PARTIAL) {
            epd_partial = 1;
            part_red = (uint16_t)payload[2] | ((uint16_t)payload[3] << 8);
        } else if (len == SM_IMG_PARTIAL_PRESET_LEN && payload[1] == SM_IMG_PARTIAL) {
            epd_partial = 1;
            part_red = (uint16_t)payload[2] | ((uint16_t)payload[3] << 8);
            if (payload[4] < EPD_PARTIAL_PRESETS)
                epd_partial_preset = payload[4];
        }
#endif
#ifdef SHELF_GREY_TEST
        if (len == SM_IMG_GREY_LEN && payload[1] == SM_IMG_GREY) {
            epd_partial = 2;
            for (n = 0; n < sizeof(epd_wave); n++)
                epd_wave[n] = payload[2 + n];
        }
#endif
        on_begin();
        if (len > 1)
            tk_img_add();
        break;
    case SM_OP_IMG_CHUNK:
        if (len <= SM_IMG_HDR)
            return 1;
        on_chunk();
        break;
    case SM_OP_IMG_END:
        on_end();
        break;
    case SM_OP_IMG_ZCHUNK:
        if (len <= SM_IMG_HDR)
            return 1;
        on_zchunk();
        break;
    case SM_OP_IMG_ZEND:
        if (len < SM_IMG_HDR)
            return 1;
        on_zend();
        break;
    default:
        return 0;
    }
    last_rx = (uint16_t)wtimer0_curtime();
    return 1;
}

uint8_t img_rx_active(void)
{
    if (active && (uint16_t)((uint16_t)wtimer0_curtime() - last_rx) > IMG_TIMEOUT_TICKS)
        abort_transfer();
    return active || refreshing;
}

uint8_t img_rx_refreshing(void)
{
    return refreshing;
}

uint32_t img_rx_panel_ticks(void)
{
    return panel_ticks;
}

uint8_t img_rx_last_status(void)
{
    return last_st;
}

uint16_t img_rx_last_ds(void)
{
    return last_ds;
}

void img_rx_idle(void)
{
    if (panel_up && !active && !refreshing)
        panel_off();
}
