/**
 * @file fw_rx.c
 * @brief Firmware receiver, see fw_rx.h and Documentation/ota-update.md
 *
 * The tag is the only part that knows the SPI flash layout (shelfota.h) and the
 * CRC; the bootloader merely re-checks them before it programs the application.
 *
 * BEGIN erases the header sector (dropping any previous, unconsumed update) and
 * every sector the image will need, so no chunk ever has to erase. That erase
 * happens inside BEGIN, i.e. right after the link layer acknowledged that frame,
 * which is why the host waits a moment before the first chunk.
 *
 * END commits only if every byte arrived and the CRC matches: the header - magic
 * included - is written last, in one 16-byte page program. A transfer that is
 * interrupted anywhere leaves no magic behind, so the bootloader keeps booting
 * the application that is still in flash.
 *
 * There is no data buffer: chunks are written straight through to the flash and
 * folded into the CRC as they arrive.
 */

#include <libmf.h>
#include <libmfwtimer.h>

#include "flash.h"
#include "fw_rx.h"
#include "shelfhw.h"
#include "shelf_id.h"
#include "shelflink.h"
#include "shelfmsg.h"
#include "shelfota.h"
#include "spi.h"

#define FW_TIMEOUT_TICKS   (10u * SHELFHW_TICKS_PER_S)

static uint8_t __xdata active;
static uint16_t __xdata total;      /* image length the host announced */
static uint16_t __xdata got;        /* bytes written so far */
static uint16_t __xdata crc_calc;
static uint16_t __xdata crc_want;
static uint16_t __xdata last_rx;
static uint16_t __xdata id;

/* flash read-back state: address, how much is left, 0 = idle, 1 = ready to send,
 * 2 = a frame is in flight, 3 = give up after repeated failures */
static uint32_t __xdata dump_addr;
static uint16_t __xdata dump_left;
static uint8_t __xdata dump_active;
static uint8_t __xdata dump_fail;
static uint8_t __xdata dump_frame[SM_DUMP_HDR + SM_DUMP_CHUNK];

static const uint8_t __xdata * __xdata msg;
static uint8_t __xdata msg_len;

/* a partial transfer a weak link broke: the contiguous prefix already in flash,
 * remembered so the next BEGIN of the same image resumes from it. got only ever
 * advances by whole SM_FW_CHUNK, so part_got is always a chunk boundary. */
static uint16_t __xdata part_total;
static uint16_t __xdata part_crc;
static uint16_t __xdata part_got;
/* one FW_STATUS report owed to the host after BEGIN (sent from the main loop) */
static uint8_t __xdata st_pending;
static uint8_t __xdata st_frame[SM_FW_STATUS_LEN];

/* A real chip reset through PCON.SWRESET, not a jump: the bootloader has to
 * start from the same state as a power-on or it can hang on its first flash
 * read. */
static void cpu_reset(void)
{
    /* PCON.SWRESET (bit 4) is the chip's own software reset: the core and the
     * peripherals restart exactly as after power-on (AND9349/D, PCON bit 4 -
     * "writing 1 resets the chip"). `ljmp 0x0000` only jumped, so the bootloader
     * inherited the application's SPI/oscillator state and hung on its first
     * flash read: the tag wrote the OTA image and then needed a manual reset
     * before the bootloader would program it. */
    PCON |= 0x10;
    for (;;)
        ;                       /* the reset takes effect here */
}

static void abort_transfer(void)
{
    /* remember a genuine partial so the next BEGIN of the same image can resume:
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

static uint16_t __xdata sectors;
static uint16_t __xdata sector_i;
static uint8_t __xdata header[OTA_HDR_BYTES];
static uint16_t __xdata off;
static uint8_t __xdata n;

static uint16_t prefix_crc(uint16_t upto)
{
    /* the image CRC over its first `upto` bytes, read back from flash: the running
     * CRC a resumed transfer must start from. Read in small blocks (no wear). */
    static uint8_t __xdata buf[64];
    uint16_t __xdata crc = OTA_CRC_INIT;
    uint16_t __xdata off;

    for (off = 0; off < upto; off += sizeof buf) {
        uint16_t __xdata n = (uint16_t)((uint16_t)(upto - off) < sizeof buf ? (upto - off) : sizeof buf);
        extflash_read(OTA_IMAGE_ADDR + off, buf, n);
        crc = ota_crc16(buf, n, crc);
    }
    return crc;
}

static void on_begin(void)
{
    uint16_t __xdata resume;

    total = (uint16_t)msg[1] | ((uint16_t)msg[2] << 8);
    crc_want = (uint16_t)msg[3] | ((uint16_t)msg[4] << 8);
    if (total < 4 || total > OTA_MAX_IMAGE) {
        log_puts("fw bad len\r\n");
        abort_transfer();
        return;
    }

    /* a weak link that broke the last transfer of this same image left a contiguous
     * prefix in flash: resume from it. The tail was already erased by that BEGIN, so
     * nothing is erased here. */
    resume = (part_total == total && part_crc == crc_want && part_got > 0
              && part_got < total) ? part_got : 0;

    extflash_power_up();
    log_puts("fw begin len=");
    log_dec(total);
    log_puts(" crc=");
    log_hex16(crc_want);
    if (resume) {
        log_puts(" resume got=");
        log_dec(resume);
    }
    log_nl();

    spi_init();
    extflash_release_powerdown();
    /* drop any stale magic: from here on there is no committed header, so a crash
     * mid-transfer can never make the bootloader flash half an image */
    if (!extflash_erase(OTA_HDR_ADDR, (uint16_t)OTA_SECTOR)) {
        log_puts("fw erase FAILED, flash busy\r\n");
        abort_transfer();
        return;
    }

    if (resume) {
        /* keep the prefix: rebuild the running CRC over it and carry on at `resume` */
        crc_calc = prefix_crc(resume);
        got = resume;
    } else {
        for (sector_i = 0; sector_i < ota_sectors_for(total); sector_i++)
            if (!extflash_erase(OTA_IMAGE_ADDR + (uint32_t)sector_i * OTA_SECTOR, (uint16_t)OTA_SECTOR)) {
                log_puts("fw erase FAILED, flash busy\r\n");
                abort_transfer();
                return;
            }
        crc_calc = OTA_CRC_INIT;
        got = 0;
    }
    active = 1;

    /* tell the host where we are so it can skip the bytes we already have */
    st_frame[0] = SM_OP_FW_STATUS;
    st_frame[1] = (uint8_t)got;
    st_frame[2] = (uint8_t)(got >> 8);
    st_frame[3] = (uint8_t)total;
    st_frame[4] = (uint8_t)(total >> 8);
    st_frame[5] = (uint8_t)crc_want;
    st_frame[6] = (uint8_t)(crc_want >> 8);
    st_pending = 1;
}

static void on_chunk(void)
{
    off = (uint16_t)msg[1] | ((uint16_t)msg[2] << 8);
    n = (uint8_t)(msg_len - SM_FW_HDR);

    if (!active || n == 0)
        return;
    if (off != got || (uint16_t)(got + n) > total) {
        /* a repeat of an earlier chunk (lost ACK) or a gap: the CRC at END
         * decides, so just ignore it */
        return;
    }
    if (!extflash_write(OTA_IMAGE_ADDR + got, msg + SM_FW_HDR, n)) {
        log_puts("fw write FAILED, flash busy\r\n");
        abort_transfer();
        return;
    }
    crc_calc = ota_crc16(msg + SM_FW_HDR, n, crc_calc);
    got += n;
}

static void on_end(void)
{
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

    ota_header_build(header, total, crc_want);
    if (!extflash_write(OTA_HDR_ADDR, header, OTA_HDR_BYTES)) {
        /* without the header the bootloader has nothing to find: say so and let
         * the tag keep the firmware it already runs instead of resetting into a
         * boot that will do nothing */
        log_puts("fw header FAILED, flash busy\r\n");
        abort_transfer();
        return;
    }
    log_puts("fw stored, resetting\r\n");
    /* the radio/flash are done: reset into the bootloader, which finds the magic */
    cpu_reset();
}

/* A hub command: pulse all four LEDs together `count` times - the "I heard you"
 * for a tag out of sight. Blocking: the next poll is already armed, so this only
 * holds the radio awake for the blink's ~1 s (count capped at 10 x ~150 ms). */
static void blink_wait_ms(uint16_t ms)
{
    while (ms--)
        delay(1000);
}

static void on_blink(uint8_t count)
{
    uint8_t i;

    if (!count)
        count = 1;
    if (count > 10)
        count = 10;
    log_puts("blink x");
    log_dec(count);
    log_nl();
    for (i = 0; i < count; i++) {
        shelfhw_led(SHELFHW_LED_WHITE, 1);
        shelfhw_led(SHELFHW_LED_BLUE, 1);
        shelfhw_led(SHELFHW_LED_GREEN, 1);
        shelfhw_led(SHELFHW_LED_RED, 1);
        blink_wait_ms(SHELFHW_LED_PULSE_MS);
        shelfhw_led(SHELFHW_LED_WHITE, 0);
        shelfhw_led(SHELFHW_LED_BLUE, 0);
        shelfhw_led(SHELFHW_LED_GREEN, 0);
        shelfhw_led(SHELFHW_LED_RED, 0);
        if (i + 1 < count)
            blink_wait_ms(SHELFHW_LED_PULSE_MS);
    }
}

uint8_t fw_rx_data(const uint8_t __xdata *payload, uint8_t len)
{
    if (len < 1)
        return 0;
    msg = payload;
    msg_len = len;

    switch (payload[0]) {
    case SM_OP_FW_BEGIN:
        if (len < 5)
            return 1;
        on_begin();
        break;
    case SM_OP_FW_CHUNK:
        if (len <= SM_FW_HDR)
            return 1;
        on_chunk();
        break;
    case SM_OP_FW_END:
        on_end();
        break;
    case SM_OP_FLASH_DUMP:
        if (len < 6)
            return 1;
        if (dump_active == 1 || dump_active == 2) {
            /* a page is still streaming: a second request would overwrite the
             * address of the one in flight and lose the rest of it */
            log_puts("dump busy\r\n");
            break;
        }
        dump_addr = (uint32_t)msg[1] | ((uint32_t)msg[2] << 8) | ((uint32_t)msg[3] << 16);
        dump_left = (uint16_t)msg[4] | ((uint16_t)msg[5] << 8);
        if (!dump_left || dump_left > SM_DUMP_MAX) {
            log_puts("dump bad len\r\n");
            break;
        }
        extflash_power_up();
        spi_init();
        extflash_release_powerdown();
        dump_fail = 0;
        dump_active = 1;
        log_puts("dump ");
        log_hex16((uint16_t)dump_addr);
        log_puts(" len=");
        log_dec(dump_left);
        log_nl();
        break;
    case SM_OP_WIPE:
        log_puts("factory reset\r\n");
        (void)shelf_id_factory_reset();
        cpu_reset();
        break;
    case SM_OP_SET_ID:
        if (len < 3)
            return 1;
        id = (uint16_t)msg[1] | ((uint16_t)msg[2] << 8);
        if (shelf_id_assign(id)) {
            log_puts("id set ");
            log_hex16(id);
            log_nl();
        } else {
            log_puts("id set FAILED\r\n");
        }
        break;
    case SM_OP_BLINK:
        if (len < 2)
            return 1;
        on_blink((uint8_t)msg[1]);
        break;
    default:
        return 0;
    }
    last_rx = (uint16_t)wtimer0_curtime();
    return 1;
}

uint8_t fw_dump_active(void)
{
    return dump_active && dump_active != 3;
}

void fw_dump_step(void)
{
    uint8_t n;

    if (dump_active != 1 || sl_busy())
        return;
    n = (dump_left > SM_DUMP_CHUNK) ? SM_DUMP_CHUNK : (uint8_t)dump_left;
    dump_frame[0] = SM_OP_FLASH_DATA;
    dump_frame[1] = (uint8_t)dump_addr;
    dump_frame[2] = (uint8_t)(dump_addr >> 8);
    dump_frame[3] = (uint8_t)(dump_addr >> 16);
    dump_frame[4] = n;
    extflash_read(dump_addr, dump_frame + SM_DUMP_HDR, n);

    dump_active = 2;
    if (sl_send(SL_NODE_HUB, SL_T_DATA, dump_frame, (uint8_t)(SM_DUMP_HDR + n)) != SL_OK) {
        dump_active = 1;            /* still busy: try again next loop */
    }
}

uint8_t fw_dump_done(uint8_t result)
{
    if (dump_active != 2)
        return 0;                   /* not a dump frame */
    if (result != SL_OK) {
        if (++dump_fail >= 3) {
            dump_active = 3;
            extflash_power_down();
            log_puts("dump aborted\r\n");
            return 1;
        }
        dump_active = 1;
        return 1;
    }
    dump_fail = 0;
    dump_addr += dump_frame[4];
    dump_left -= dump_frame[4];
    if (!dump_left) {
        dump_active = 0;
        extflash_power_down();
        log_puts("dump done\r\n");
    } else {
        dump_active = 1;
    }
    return 1;
}

uint8_t fw_rx_active(void)
{
    if (active && (uint16_t)((uint16_t)wtimer0_curtime() - last_rx) > FW_TIMEOUT_TICKS)
        abort_transfer();
    return active;
}

/* The owed FW_STATUS report, sent from the main loop and only while the radio is
 * idle, so it never fights a frame the host is sending. Best effort: if it is lost
 * the host simply times out and starts the transfer from zero. */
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
