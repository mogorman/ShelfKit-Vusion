#ifndef SL_FRAME_H
#define SL_FRAME_H
/*
 * sl_frame.h - the ShelfKit 868 MHz air frame, for the CC1101 radio path.
 *
 * This is the byte-exact wire format the AX5043 (Vusion tag / Vusion-Hub) uses,
 * so a CC1101 hub can talk to unmodified AX5043 tags and vice versa (mixed
 * fleet). It is pure C with no radio, timers or SDCC __xdata: it compiles both
 * into the ESP32 firmware and into a host test (tools/test_sl_frame.c).
 *
 * On air, one frame is:
 *
 *   [0]    len            = 9 + data_len      (counts itself + addr + sl frame, not the CRC)
 *   [1]    dest node id, low byte
 *   [2]    dest node id, high byte
 *   [3]    network id
 *   [4]    version (high nibble) | type (low nibble)   <=== sl frame begins
 *   [5]    flags            bit0 = retry
 *   [6]    source node id, low byte
 *   [7]    source node id, high byte
 *   [8]    sequence number
 *   [9..]  data, 0..32 bytes
 *   [n-2]  crc low  = ~crc & 0xFF
 *   [n-1]  crc high = (~crc >> 8) & 0xFF
 *
 * where crc = slf_crc16() over bytes [0 .. n-3] (everything before the two CRC
 * bytes), and n = 11 + data_len (11..43). The two CRC bytes are the bit-inverted
 * CRC, low byte first. Re-running slf_crc16() over the whole frame (data + the
 * two CRC bytes) yields the fixed residual SLF_CRC_RESIDUAL (0xB001) - that is
 * the whole receive-side integrity check.
 *
 * The AX5043 does the address match and CRC in hardware; the CC1101 does both
 * in software (its hardware CRC-16 is a different, fixed algorithm), which is
 * exactly why this module exists.
 */

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SLF_VERSION       1
#define SLF_T_POLL        1   /* tag  -> hub, answered by POLL_RSP */
#define SLF_T_POLL_RSP    2   /* hub  -> tag, response to POLL */
#define SLF_T_DATA        3   /* initiator -> responder, answered by ACK */
#define SLF_T_ACK         4   /* automatic response to DATA, no payload */
#define SLF_F_RETRY       0x01

#define SLF_HDR_LEN       5   /* sl frame header: [type|ver][flags][src lo][src hi][seq] */
#define SLF_MAX_PAYLOAD   32

#define SLF_WIRE_OVERHEAD 6   /* len(1) + addr(3) + crc(2) around the sl frame */
#define SLF_WIRE_MIN      (SLF_HDR_LEN + SLF_WIRE_OVERHEAD)              /* 11, data_len 0 */
#define SLF_WIRE_MAX      (SLF_HDR_LEN + SLF_MAX_PAYLOAD + SLF_WIRE_OVERHEAD) /* 43, data_len 32 */
#define SLF_CRC_RESIDUAL  0xB001

/* A parsed sl frame (the part inside the wire frame). `data` points into the
 * buffer passed to slf_wire_unpack and is valid only while that buffer lives. */
struct slf_frame {
    uint8_t type;
    uint8_t flags;
    uint16_t src;
    uint8_t seq;
    uint8_t dlen;
    const uint8_t *data;
};

/* CRC-16/MODBUS: reflected poly 0xA001, init 0xFFFF, LSB first. This is the
 * exact crc_crc16() the AX5043 engine appends (see axradio/config.c). */
uint16_t slf_crc16(const uint8_t *d, uint16_t n);

/* Build the sl frame (header + data) into f. Returns its length (5..37), or 0
 * if data is too long. Same layout as sl_proto's sl_frame_build(). */
uint8_t slf_build(uint8_t *f, uint8_t type, uint8_t flags, uint16_t src,
                  uint8_t seq, const uint8_t *data, uint8_t len);

/* Wrap an sl frame into a full on-air frame in w: prepend len + 3-byte
 * destination address, append the two CRC bytes. Returns the frame length
 * (11..43). w must hold at least SLF_WIRE_MAX bytes. */
uint8_t slf_wire_pack(uint8_t *w, uint16_t dst, uint8_t net,
                      const uint8_t *slf, uint8_t slf_len);

/* Parse and verify a full on-air frame. Returns 1 and fills *out (plus *dst,
 * *net) when the length, version, type and CRC all check out; 0 otherwise. */
int slf_wire_unpack(const uint8_t *w, uint8_t n, uint16_t *dst, uint8_t *net,
                    struct slf_frame *out);

#ifdef __cplusplus
}
#endif

#endif /* SL_FRAME_H */
