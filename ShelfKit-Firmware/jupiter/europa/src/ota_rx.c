/**
 * @file ota_rx.c
 * @brief Unicast and multicast OTA firmware receiver (see shelfota.h, shelfmsg.h)
 *
 * Chunks stream directly into SPI flash without buffering. The transient verify /
 * MISS frame buffer lives in Bank 1 XRAM (scratch.misc.mc_frame), while the
 * multicast received-chunk bitmap mc_map[90] stays in Bank 0 retained XRAM so
 * it survives MCU Sleep between multicast windows and repair rounds.
 */

#include <libmf.h>
#include <libmfwtimer.h>

#include "flash.h"
#include "fw_rx.h"
#include "scratch.h"
#include "shelfhw.h"
#include "shelflink.h"
#include "shelfmsg.h"
#include "shelfboard.h"
#include "shelfota.h"
#include "tagkey.h"
#include "spi.h"
#include "shelf_config.h"

#define FW_TIMEOUT_TICKS   (10u * SHELFHW_TICKS_PER_S)
#define mc_frame           (scratch.misc.mc_frame)

static uint8_t  __xdata active;
static uint16_t __xdata total;
static uint16_t __xdata got;
static uint16_t __xdata crc_calc;
static uint16_t __xdata crc_want;
static uint16_t __xdata last_rx;

/* A partial transfer a weak link broke: the contiguous prefix already in flash,
 * remembered so the next BEGIN of the same image resumes from it. got only ever
 * advances by whole chunks, so part_got is always a chunk boundary. */
static uint16_t __xdata part_total;
static uint16_t __xdata part_crc;
static uint16_t __xdata part_got;
/* one FW_STATUS report owed to the host after BEGIN (sent from the main loop) */
static uint8_t __xdata st_pending;
static uint8_t __xdata st_frame[SM_FW_STATUS_LEN];

/* Multicast state: 0=none, 1=joined/waiting, 2=listening, 3=collected/repair */
static uint8_t  __xdata mc;
static uint8_t  __xdata mc_group;
static uint8_t  __xdata mc_win_s;
static uint8_t  __xdata mc_csize;
static uint16_t __xdata mc_chunks;
static uint16_t __xdata mc_own;
static uint16_t __xdata mc_left_ds;
static uint8_t  __xdata mc_report;       /* 1 = MISS due, 2 = in flight */
static uint8_t  __xdata mc_rfail;
static uint8_t  __xdata mc_map[(SM_MC_MAX_CHUNKS + 7u) / 8u]; /* retained Bank 0 */
static struct wtimer_desc __xdata mc_timer;

/* Board marker scanner across chunk boundaries ('SKBD' XOR 0x20, id, ~id) */
static uint8_t __xdata bd_state;
static uint8_t __xdata bd_id;

void ota_cpu_reset(void)
{
    /* Clear libmf's sleep-resume marker so the bootloader always runs its OTA check */
    *(__idata volatile uint8_t *)0xFF = 0;
    *(__idata volatile uint8_t *)0xFE = 0;
    /* Release flash from deep power-down so the bootloader can read JEDEC + header */
    spi_init();
    extflash_release_powerdown();
    PCON |= 0x10;
    for (;;)
        ;
}

static void board_scan(const uint8_t __xdata *p, uint8_t len) __reentrant
{
    static const uint8_t __code magic[4] = { 's', 'k', 'b', 'd' };

    while (len--) {
        uint8_t c = *p++;
        if (bd_state >= 6)
            return;
        if (bd_state == 4) {
            bd_id = c;
            bd_state = 5;
            continue;
        }
        if (bd_state == 5) {
            bd_state = (c == (uint8_t)~bd_id && bd_id == SHELF_BOARD_ID) ? 6 : 0;
            continue;
        }
        if ((uint8_t)(c ^ 0x20) == magic[bd_state])
            bd_state++;
        else
            bd_state = ((uint8_t)(c ^ 0x20) == 's') ? 1 : 0;
    }
}

static void abort_transfer(void)
{
    /* Remember a genuine partial so the next BEGIN of the same image can resume:
     * got is the contiguous prefix already written. A 0-byte start, or a transfer
     * that reached the end (got==total) with a bad CRC, has nothing to resume. */
    if (active && got > 0 && got < total) {
        part_total = total;
        part_crc = crc_want;
        part_got = got;
    }
    active = 0;
    st_pending = 0;
    extflash_power_down();
}

static uint8_t erase_area(void) __reentrant
{
    uint16_t sectors, i;

    extflash_open();
    if (!extflash_erase(OTA_HDR_ADDR, (uint16_t)OTA_SECTOR))
        return 0;
    sectors = ota_sectors_for(total);
    for (i = 0; i < sectors; i++)
        if (!extflash_erase(OTA_IMAGE_ADDR + (uint32_t)i * OTA_SECTOR, (uint16_t)OTA_SECTOR))
            return 0;
    return 1;
}

/* Rebuild crc_calc over the first `upto` bytes already in flash: the running
 * CRC a resumed transfer starts from. */
static void prefix_crc(uint16_t upto) __reentrant
{
    uint16_t off;
    uint8_t n;

    crc_calc = OTA_CRC_INIT;
    for (off = 0; off < upto; off = (uint16_t)(off + n)) {
        n = (uint8_t)((upto - off > 64u) ? 64u : (upto - off));
        extflash_read(OTA_IMAGE_ADDR + off, mc_frame, n);
        crc_calc = ota_crc16(mc_frame, n, crc_calc);
    }
}

static void mc_arm(void)
{
    uint16_t ds = (mc_left_ds > 1000u) ? 1000u : mc_left_ds;

    if (!ds)
        ds = 1;
    mc_left_ds -= ds;
    wtimer0_remove(&mc_timer);
    mc_timer.time = (uint32_t)ds * SHELFHW_TICKS_PER_S / 10u;
    if (!mc_timer.time)
        mc_timer.time = 1;
    wtimer0_addrelative(&mc_timer);
}

static void mc_stop(void)
{
    wtimer0_remove(&mc_timer);
    sl_set_local(mc_own, SHELF_NET_ID);
    extflash_power_down();
    mc = 3;
    tag_mc_radio(0);
#if SHELF_LOG_COMPILED
    {
        uint16_t k, have = 0;
        for (k = 0; k < mc_chunks; k++)
            if (mc_map[k >> 3] & (uint8_t)(1u << (k & 7)))
                have++;
        log_puts("mc done ");
        log_dec(have);
        log_puts("/");
        log_dec(mc_chunks);
        log_nl();
    }
#endif
}

static void mc_cancel(void)
{
    wtimer0_remove(&mc_timer);
    if (mc == 2) {
        sl_set_local(mc_own, SHELF_NET_ID);
        tag_mc_radio(0);
    }
    mc = 0;
    mc_report = 0;
}

static void mc_timer_cb(struct wtimer_desc __xdata *desc)
{
    (void)desc;
    if (mc_left_ds) {
        mc_arm();
        return;
    }
    if (mc == 1) {
        if (sl_busy()) {
            mc_left_ds = 2;
            mc_arm();
            return;
        }
        mc_own = sl_local();
        extflash_open();
        tag_mc_radio(1);
        sl_set_local(SM_MC_ADDR(mc_group), SHELF_NET_ID);
        mc = 2;
        mc_left_ds = (uint16_t)mc_win_s * 10u;
        mc_arm();
        log_puts("mc listen\r\n");
    } else if (mc == 2) {
        mc_stop();
    }
}

static void on_join(const uint8_t __xdata *msg) __reentrant
{
    uint8_t k;

    mc_cancel();
    active = 0;
    mc_group   = msg[1];
    mc_left_ds = (uint16_t)msg[2] | ((uint16_t)msg[3] << 8);
    mc_win_s   = msg[4];
    total      = (uint16_t)msg[5] | ((uint16_t)msg[6] << 8);
    crc_want   = (uint16_t)msg[7] | ((uint16_t)msg[8] << 8);
    mc_csize   = msg[9];
    if (total < 4 || total > OTA_MAX_IMAGE || mc_csize < 64
        || mc_csize > SL_MAX_PAYLOAD - SL_W_HDR - SM_FW_HDR || !mc_win_s) {
        log_puts("mc bad join\r\n");
        return;
    }
    mc_chunks = (uint16_t)((total + mc_csize - 1u) / mc_csize);
    if (mc_chunks > SM_MC_MAX_CHUNKS) {
        log_puts("mc bad join\r\n");
        return;
    }
    if (!erase_area()) {
        log_puts("fw erase FAILED, flash busy\r\n");
        extflash_power_down();
        return;
    }
    extflash_power_down();
    for (k = 0; k < sizeof(mc_map); k++)
        mc_map[k] = 0;
    mc = 1;
    mc_timer.handler = mc_timer_cb;
    log_puts("mc join g=");
    log_hex8(mc_group);
    log_puts(" in ");
    log_dec(mc_left_ds);
    log_puts(" ds len=");
    log_dec(total);
    log_nl();
    mc_arm();
}

static void mc_chunk(const uint8_t __xdata *data, uint16_t off, uint8_t n) __reentrant
{
    uint16_t k;

    if (off % mc_csize)
        return;
    k = off / mc_csize;
    if (k >= mc_chunks || (mc_map[k >> 3] & (uint8_t)(1u << (k & 7)))
        || (uint16_t)(off + n) > total)
        return;
    if (mc == 3 && !active)
        return;
    if (!extflash_write(OTA_IMAGE_ADDR + off, data, n)) {
        log_puts("fw write FAILED, flash busy\r\n");
        return;
    }
    mc_map[k >> 3] |= (uint8_t)(1u << (k & 7));
}

static uint8_t mc_verify(void) __reentrant
{
    uint16_t k, off;
    uint8_t n;

    for (k = 0; k < mc_chunks; k++)
        if (!(mc_map[k >> 3] & (uint8_t)(1u << (k & 7)))) {
            log_puts("mc end, chunks missing\r\n");
            return 0;
        }
    extflash_open();
    crc_calc = OTA_CRC_INIT;
    bd_state = 0;
    for (off = 0; off < total; off = (uint16_t)(off + n)) {
        n = (uint8_t)((total - off > 64u) ? 64u : (total - off));
        extflash_read(OTA_IMAGE_ADDR + off, mc_frame, n);
        crc_calc = ota_crc16(mc_frame, n, crc_calc);
        board_scan(mc_frame, n);
    }
    mc = 0;
    active = 1;
    got = total;
    return 1;
}

static void on_begin(const uint8_t __xdata *msg) __reentrant
{
    mc_cancel();
    total    = (uint16_t)msg[1] | ((uint16_t)msg[2] << 8);
    crc_want = (uint16_t)msg[3] | ((uint16_t)msg[4] << 8);
    if (total < 4 || total > OTA_MAX_IMAGE) {
        log_puts("fw bad len\r\n");
        abort_transfer();
        return;
    }
    /* A weak link that broke the last transfer of this same image left a contiguous
     * prefix in flash: resume from it. The tail was already erased by that BEGIN, so
     * nothing there is erased again. */
    got = (part_total == total && part_crc == crc_want && part_got > 0
           && part_got < total) ? part_got : 0;

    log_puts("fw begin len=");
    log_dec(total);
    log_puts(" crc=");
    log_hex16(crc_want);
    if (got) {
        log_puts(" resume got=");
        log_dec(got);
    }
    log_nl();
    if (got) {
        /* keep the prefix: rebuild the running CRC over it and carry on at `got`.
         * bd_state is kept too - the board marker in the prefix was already matched. */
        extflash_open();
        if (!extflash_erase(OTA_HDR_ADDR, (uint16_t)OTA_SECTOR)) {
            log_puts("fw erase FAILED, flash busy\r\n");
            abort_transfer();
            return;
        }
        prefix_crc(got);
    } else {
        if (!erase_area()) {
            log_puts("fw erase FAILED, flash busy\r\n");
            abort_transfer();
            return;
        }
        crc_calc = OTA_CRC_INIT;
        got = 0;
        bd_state = 0;
    }
    active = 1;
    st_frame[0] = SM_OP_FW_STATUS;
    st_frame[1] = (uint8_t)got;
    st_frame[2] = (uint8_t)(got >> 8);
    st_frame[3] = (uint8_t)total;
    st_frame[4] = (uint8_t)(total >> 8);
    st_frame[5] = (uint8_t)crc_want;
    st_frame[6] = (uint8_t)(crc_want >> 8);
    st_pending = 1;
}

static void on_chunk(const uint8_t __xdata *msg, uint8_t len) __reentrant
{
    uint16_t off = (uint16_t)msg[1] | ((uint16_t)msg[2] << 8);
    uint8_t n = (uint8_t)(len - SM_FW_HDR);

    if (!n)
        return;
    if (mc >= 2) {
        mc_chunk(msg + SM_FW_HDR, off, n);
        return;
    }
    if (!active || off != got || (uint16_t)(got + n) > total)
        return;
    if (!extflash_write(OTA_IMAGE_ADDR + got, msg + SM_FW_HDR, n)) {
        log_puts("fw write FAILED, flash busy\r\n");
        abort_transfer();
        return;
    }
    crc_calc = ota_crc16(msg + SM_FW_HDR, n, crc_calc);
    board_scan(msg + SM_FW_HDR, n);
    got += n;
}

/* A locked tag wants a MAC over the image as it is in the flash now, so it also covers what
 * came by multicast. About 1.5 s for 30 KB. */
static uint8_t key_ok(void) __reentrant
{
    uint16_t off;
    uint8_t n;

    if (!tk_locked())
        return 1;
    tk_fw_len = total;
    tk_fw_start();
    for (off = 0; off < total; off = (uint16_t)(off + n)) {
        n = (uint8_t)((total - off > 64u) ? 64u : (total - off));
        extflash_read(OTA_IMAGE_ADDR + off, mc_frame, n);
        sk_p = mc_frame;
        sk_n = n;
        sk_mac_add();
    }
    return tk_fw_ok();
}

static void on_end(void) __reentrant
{
    if (mc >= 2 && !mc_verify())
        return;
    if (!active) {
        log_puts("fw end, not active\r\n");
        return;
    }
    if (got != total) {
        log_puts("fw short got=");
        log_dec(got);
        log_puts("/");
        log_dec(total);
        log_nl();
        abort_transfer();
        return;
    }
    if (crc_calc != crc_want) {
        log_puts("fw crc bad ");
        log_hex16(crc_calc);
        log_puts("/");
        log_hex16(crc_want);
        log_nl();
        abort_transfer();
        return;
    }
    if (bd_state != 6) {
        log_puts("fw wrong board\r\n");
        abort_transfer();
        return;
    }
    if (!key_ok()) {
        abort_transfer();
        return;
    }
    ota_header_build(mc_frame, total, crc_want);
    if (!extflash_write(OTA_HDR_ADDR, mc_frame, OTA_HDR_BYTES)) {
        log_puts("fw header FAILED, flash busy\r\n");
        abort_transfer();
        return;
    }
    log_puts("fw stored, resetting\r\n");
    ota_cpu_reset();
}

uint8_t ota_rx_data(const uint8_t __xdata *payload, uint8_t len) __reentrant
{
    switch (payload[0]) {
    case SM_OP_FW_BEGIN:
        if (len >= 5)
            on_begin(payload);
        break;
    case SM_OP_FW_CHUNK:
        if (len > SM_FW_HDR)
            on_chunk(payload, len);
        break;
    case SM_OP_FW_END:
        on_end();
        break;
    case SM_OP_MC_JOIN:
        if (len >= SM_MC_JOIN_LEN)
            on_join(payload);
        break;
    case SM_OP_MC_DONE:
        if (mc == 2)
            mc_stop();
        break;
    case SM_OP_MC_STATUS:
        if (mc == 3) {
            extflash_open();
            active = 1;
        }
        mc_report = 1;
        mc_rfail = 0;
        break;
    default:
        return 0;
    }
    last_rx = (uint16_t)wtimer0_curtime();
    return 1;
}

uint8_t ota_mc_report_pending(void)
{
    return mc_report;
}

uint8_t ota_mc_report_done(uint8_t result)
{
    if (mc_report != 2)
        return 0;
    if (result == SL_OK || ++mc_rfail >= 3)
        mc_report = 0;
    else
        mc_report = 1;
    return 1;
}

void fw_mc_step(void) __reentrant
{
    uint8_t bytes, k;

    if (mc_report != 1 || sl_busy())
        return;
    mc_frame[0] = SM_OP_MC_MISS;
    if (mc < 2) {
        mc_frame[1] = mc_frame[2] = mc_frame[3] = 0;
        bytes = 0;
    } else {
        mc_frame[1] = (uint8_t)mc_chunks;
        mc_frame[2] = (uint8_t)(mc_chunks >> 8);
        mc_frame[3] = mc_csize;
        bytes = (uint8_t)((mc_chunks + 7u) >> 3);
        for (k = 0; k < bytes; k++)
            mc_frame[4 + k] = (uint8_t)~mc_map[k];
        if (mc_chunks & 7)
            mc_frame[3 + bytes] &= (uint8_t)((1u << (mc_chunks & 7)) - 1u);
    }
    if (sl_send(SL_NODE_HUB, SL_T_DATA, mc_frame, (uint8_t)(4u + bytes)) == SL_OK)
        mc_report = 2;
}

uint8_t fw_rx_active(void)
{
    if (mc == 2)
        return 1;
    if (active && (uint16_t)((uint16_t)wtimer0_curtime() - last_rx) > FW_TIMEOUT_TICKS)
        abort_transfer();
    return active;
}

/* The owed FW_STATUS report: sent from the main loop, only while the radio is idle.
 * Best effort: if it is lost the host simply times out and starts from zero. */
uint8_t fw_status_pending(void)
{
    return st_pending;
}

void fw_status_step(void)
{
    if (!st_pending || sl_busy())
        return;
    if (sl_send(SL_NODE_HUB, SL_T_DATA, st_frame, SM_FW_STATUS_LEN) == SL_OK)
        st_pending = 0;
}
