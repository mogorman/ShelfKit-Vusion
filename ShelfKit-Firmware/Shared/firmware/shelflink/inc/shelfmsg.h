/**
 * @file shelfmsg.h
 * @brief Application payloads carried by shelflink, shared by Hub and tag
 *
 * POLL (tag -> hub), SM_POLL_LEN bytes:
 *   [0..1] tag uptime in seconds, little endian (wraps after 18 h)
 *   [2]    attempts the previous poll needed (0 = none yet)
 *   [3]    RSSI in dBm (signed) of the hub's previous answer, 0 = none yet
 *   [4..5] supply voltage, volts*256
 *   [6..7] CRC-16 of the last successfully-refreshed image (0x0000 = none yet)
 *   [8..]  only on a poll started by an NFC tap: firmware version, build, power stats
 *
 * POLL_RSP (hub -> tag), SM_RSP_LEN bytes:
 *   [0]    command for the tag, SM_CMD_*
 *   [1]    RSSI in dBm (signed) the hub measured on this poll
 */

#ifndef SHELFMSG_H
#define SHELFMSG_H

#define SM_POLL_LEN         8
#define SM_POLL_UPTIME_LO   0
#define SM_POLL_UPTIME_HI   1
#define SM_POLL_ATTEMPTS    2
#define SM_POLL_RSSI        3
/* supply voltage in volts*256 (3.00 V -> 0x0300), measured by the tag at each poll */
#define SM_POLL_VDD_LO      4
#define SM_POLL_VDD_HI      5
/* CRC-16 of the last successfully-refreshed image, or 0x0000 if the tag has
 * never shown (or the checksum the tag's own XRAM, so a power cycle clears it).
 * The server keeps its own copy of what it last pushed, so it can tell which tags drifted. */
#define SM_POLL_IMGCHK_LO   6
#define SM_POLL_IMGCHK_HI   7

/* Extended POLL, sent only for a poll the user started by tapping the tag with a phone
 * (len SM_POLL_EXT_LEN): which firmware this tag runs and its latest power figures.
 * Normal poll stays SM_POLL_LEN bytes - nothing extra goes over the air on idle fleet. */
#define SM_POLL_EXT_LEN     20
#define SM_POLL_FW_MAJOR    8
#define SM_POLL_FW_MINOR    9
#define SM_POLL_FW_PATCH    10
#define SM_POLL_FW_BUILD_LO 11      /* build counter, little endian */
#define SM_POLL_FW_BUILD_HI 12
#define SM_POLL_AVG_UA_LO   13      /* average current since boot, microamps */
#define SM_POLL_AVG_UA_HI   14
#define SM_POLL_LIFE_D_LO   15      /* estimated battery life in days (CR2450), 0xFFFF = n/a */
#define SM_POLL_LIFE_D_HI   16
#define SM_POLL_IVL_LO      17      /* next wakeup interval, seconds (little endian */
#define SM_POLL_IVL_HI      18
#define SM_POLL_EVT         19      /* what started this poll: 0 none/boot, 1 NFC tap */

/* Extended POLL carrying the outcome of the last completed panel refresh (len
 * SM_POLL_IMG_LEN): did the waveform actually run. Sent once, like the NFC poll, so a
 * bench can see over the radio whether a (fast) partial window really drove the glass -
 * the tag's own UART is off during panel ops (RST shares the UART RX pin), so this is the
 * reliable channel. The refresh time stays in the tag's own log. */
#define SM_POLL_IMG_LEN     9
#define SM_POLL_IMG_BUSY    8       /* low 2 bits: 0 = never ran, 1 = ran + settled, 2 = timed out; bit 3 = fast B/W path */

#define SM_RSP_LEN          3
#define SM_RSP_CMD          0
#define SM_RSP_RSSI         1
/* The hub may ask for a longer gap before the next check-in, in 10 s units
 * (0 = none). This is the "AP instruction" half of the adaptive backoff. */
#define SM_RSP_DELAY        2

#define SM_CMD_NONE         0
/* The hub has something for this tag: keep the receiver open. Without it the
 * tag closes its listening window after a short grace, which is most of the
 * power saving on an idle fleet. */
#define SM_CMD_DATA         0x01

/*
 * Image transfer (hub -> tag), carried in DATA frames. The tag streams the
 * chunks straight into the e-paper controller, so nothing is buffered and the
 * chunks must arrive in order (the hub waits for each ACK before the next).
 *
 *   [0]  opcode
 *   BEGIN  : [1..2] CRC-16 of the whole image (LE) - the tag stores it and reports it
 *            in its polls so the server knows the glass matches what was pushed.
 *            Older tags ignore the two bytes; newer tags read them when present.
 *   CHUNK  : [1] plane (SM_PLANE_*), [2..3] offset in the plane (LE),
 *            [4..] data, 1..SM_IMG_CHUNK bytes
 *   END    : refreshes the panel if both planes arrived complete
 *
 * Planes are in the epd.h framebuffer format, plane 0 (black/white) first.
 */
#define SM_OP_IMG_BEGIN     1
#define SM_OP_IMG_CHUNK     2
#define SM_OP_IMG_END       3

#define SM_PLANE_BW         0
#define SM_PLANE_RED        1

#define SM_IMG_HDR          4
#define SM_IMG_CHUNK        28      /* SL_MAX_PAYLOAD - SM_IMG_HDR */
/* BEGIN carries the full-image CRC-16 in [1..2] (little endian). A tag with no image yet
 * reports 0x0000; the server keeps what it last pushed and re-pushing is a no-op then. */
#define SM_IMG_BEGIN_CRC_LO 1
#define SM_IMG_BEGIN_CRC_HI 2
#define SM_IMG_BEGIN_HDR    3       /* opcode + CRC; older tags sent opcode only */

/*
 * Partial-window image (hub -> tag / hub -> hub panel): WBEGIN instead of
 * BEGIN, then the same CHUNKs and END. The window is always full width,
 * rows y0..y0+h-1, and BOTH planes follow as h*19 bytes each (red as 0xFF
 * rows when nothing red changed): after the panel's rail cycle its SRAM is
 * blank, so a window refresh always needs the window's red data too, or the
 * red drive inside the window is undefined. END refreshes only the window
 * (IL0373 PTL/PTIN/PTOUT), in a time roughly proportional to h.
 *
 *   WBEGIN : [1..2] y0 (LE), [3..4] h (LE), [5..6] full-image CRC-16 (LE) - the
 *            window updates a band but the CRC still covers the whole frame, so a
 *            tag reporting it means the full frame on the glass matches.
 *   CHUNK  : [1] plane, [2..3] offset within the window's plane (LE)
 *   END    : refreshes the window if both planes arrived complete
 *
 * A seventh byte is optional and older firmware ignores it:
 *   [7]    SM_WB_FAST: drive the window with the fast B/W register LUTs
 *          instead of the OTP waveform - no flashing, ~0.5 s. Red is not
 *          driven at all, and the two planes change meaning: plane 0 is
 *          the OLD B/W rows of the window, plane 1 the NEW. Only send it
 *          when the window holds no red ink (the server checks).
 */
#define SM_OP_IMG_WBEGIN    13
#define SM_IMG_WBEGIN_HDR   5
#define SM_IMG_WBEGIN_CRC_LO 5      /* full-image CRC-16, always present (LE) */
#define SM_IMG_WBEGIN_CRC_HI 6
#define SM_IMG_WBEGIN_FAST  7       /* optional: SM_WB_FAST */
#define SM_WB_FAST          0x01

/*
 * Compressed planes (ECO chain coding, Documentation/ECO-ESL-ImageCompression.pdf;
 * encoder ShelfKit-Server/shelfkit/eco.py, decoder Vusion/src/eco_rx.c). Either
 * plane may come compressed instead of as CHUNKs; the order stays BW, then RED.
 *
 *   ZCHUNK : [1] plane, [2..3] offset in the compressed file (LE), [4..] data
 *   ZEND   : [1] plane, [2..3] compressed length (LE) - the tag decodes the file
 *            straight into the panel (~0.5 s, it answers nothing meanwhile)
 *
 * A compressed plane may be at most SM_ECO_MAX bytes (the tag's buffer); the
 * server sends larger ones (dithered photos) as plain CHUNKs.
 */
#define SM_OP_IMG_ZCHUNK    11
#define SM_OP_IMG_ZEND      12
#define SM_ECO_MAX          2560

/*
 * Firmware update (hub -> tag), also carried in DATA frames, one frame per
 * chunk and in order (the hub waits for each ACK as it does for images).
 * The tag writes the chunks into its SPI flash and only commits them, with a
 * magic sequence the bootloader looks for, once the whole image and its CRC
 * have arrived.
 *
 *   [0]  opcode
 *   BEGIN : [1..2] image length (LE), [3..4] CRC-16 of the image (LE)
 *   CHUNK : [1..2] offset into the image (LE), [3..] data, 1..SM_FW_CHUNK bytes
 *   END   : (no more bytes) verify, commit the header and reset into the
 *           bootloader, which flashes the image and clears the magic
 *
 * Layout in the SPI flash and the CRC definition: shelfota.h.
 */
#define SM_OP_FW_BEGIN      4
#define SM_OP_FW_CHUNK      5
#define SM_OP_FW_END        6

#define SM_FW_HDR           3
#define SM_FW_CHUNK         28      /* SL_MAX_PAYLOAD - SM_FW_HDR */

/*
 * Identity assignment (hub -> tag), one DATA frame:
 *   [0]  SM_OP_SET_ID, [1..2] node id (LE)
 *
 * The tag stores it, reads it back, then moves its radio address to it, so from
 * the next poll on the hub sees the new id. The net id is not on the wire: every
 * tag in a fleet shares the built-in one.
 */
#define SM_OP_SET_ID        7

/*
 * Factory reset (hub -> tag), one DATA frame: [0] SM_OP_WIPE.
 * Erases every flash sector the firmware owns and resets, so the tag comes back
 * with a fresh random id and no pending image. Nothing else is sent with it.
 */
#define SM_OP_WIPE          8

/*
 * LED blink (hub -> tag), one DATA frame: [0] SM_OP_BLINK, [1] pulse count.
 * The tag pulses all four LEDs (white/blue/green/red) together that many times -
 * a "yes, I heard you" for a tag out of sight. While it blinks the tag is driving
 * the LEDs, so it does not poll. The count is capped on the tag (max 10).
 */
#define SM_OP_BLINK         14

/*
 * SPI flash read-back (hub -> tag, tag -> hub), one request and a stream of
 * replies. Used to inspect a tag without opening it: the identity record, the
 * OTA header, whatever is actually on the chip.
 *
 *   request  [0] SM_OP_FLASH_DUMP, [1..3] address (LE 24), [4..5] length (LE)
 *   reply    [0] SM_OP_FLASH_DATA, [1..3] address (LE 24), [4] n, [5..] n bytes
 *
 * Replies are DATA frames sent back to the hub, which prints them as hex on its
 * UART; Tooling/flash-read.py puts them back together. One request covers at
 * most SM_DUMP_MAX bytes - the host splits bigger reads.
 */
#define SM_OP_FLASH_DUMP    9
#define SM_OP_FLASH_DATA    10
#define SM_DUMP_HDR         5       /* opcode + 3 address + n */
#define SM_DUMP_CHUNK       26      /* SL_MAX_PAYLOAD - SM_DUMP_HDR */
#define SM_DUMP_MAX         4096

/*
 * OTA progress (tag -> hub, one DATA frame, sent once right after BEGIN): the tag
 * tells the host how much of the image it already holds, so the host can skip the
 * bytes it has and resume a transfer that a weak link broke part-way.
 *
 *   [0] SM_OP_FW_STATUS, [1..2] got (LE, contiguous bytes already in flash),
 *   [3..4] total (LE), [5..6] CRC-16 of the image (LE) - so the host can tell a
 *   partial of the SAME image (skip to got) from one of a different one (restart)
 */
#define SM_OP_FW_STATUS     15
#define SM_FW_STATUS_LEN    7       /* opcode + got + total + crc */

#endif /* SHELFMSG_H */
