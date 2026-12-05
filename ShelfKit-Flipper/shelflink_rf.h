#pragma once

#include <stdint.h>
#include <stddef.h>

// On-air shelflink frame for the CC1101 (host-testable; no radio, no timers).
//
// The CC1101 emits these bytes as a 2-FSK bit stream at 100 kbit/s; a tag's
// AX5043 receives them. The byte layout, syncword and CRC must match
// ShelfKit-Firmware/Shared/firmware/shelflink + axradio/config.c bit-for-bit,
// so this is the single source of truth for the over-the-air framing.
//
// On air (what goes in the CC1101 TX FIFO):
//   [0x7E x 14]            preamble, 112 bits
//   [CC AA CC AA]          syncword, 32 bits
//   [LEN]                  length, 1 byte
//   [dst_lo dst_hi net]    MAC address, 3 bytes (hardware filtered on the tag)
//   [(VER<<4|type) flags src_lo src_hi seq]  shelflink header, 5 bytes
//   [payload...]           0..SL_MAX_PAYLOAD bytes
//   [crc_lo crc_hi]        inverted CRC-16/CCITT, low byte first

#define SRRF_PREAMBLE_BYTE 0x7E
#define SRRF_PREAMBLE_BYTES 14 // 112 bits
#define SRRF_SYNC0 0xCC
#define SRRF_SYNC1 0xAA
#define SRRF_SYNC2 0xCC
#define SRRF_SYNC3 0xAA

#define SRRF_VERSION 1
#define SRRF_HDR 5
#define SRRF_MAX_PAYLOAD 32

// frame types (SL_T_*)
#define SRRF_T_POLL 1
#define SRRF_T_POLL_RSP 2
#define SRRF_T_DATA 3
#define SRRF_T_ACK 4

// SM_OP_* subset carried in DATA payloads
#define SRRF_OP_IMG_BEGIN 1
#define SRRF_OP_IMG_CHUNK 2
#define SRRF_OP_IMG_END 3
#define SRRF_OP_SET_ID 7
#define SRRF_OP_WIPE 8
#define SRRF_OP_BLINK 14

// Tunable on-air framing assumption (see .c). The AX5043's length field counts
// the address + shelflink frame; whether it also counts the 2 CRC bytes could
// go either way and is the one thing only a real tag can settle.
#define SRRF_LEN_INCLUDES_CRC 0

// Build the full on-air byte stream (preamble..crc) into `out`. `out` must be
// at least SRRF_MAX_LEN. Returns total bytes, 0 if the payload is too long.
#define SRRF_MAX_LEN (SRRF_PREAMBLE_BYTES + 4 + 1 + 3 + SRRF_HDR + SRRF_MAX_PAYLOAD + 2)
size_t srrf_build(
    uint8_t* out,
    uint8_t type,
    uint8_t flags,
    uint16_t src,
    uint16_t dst,
    uint8_t net,
    uint8_t seq,
    const uint8_t* payload,
    size_t plen);

// Parse a stream that starts at the LEN byte (preamble/sync already stripped by
// the radio layer) and runs through the 2 CRC bytes. Verifies the CRC residue,
// fills *type/*src/*seq and copies the payload into `out` (cap `outcap`).
// Returns the payload length, 0 if the frame is short, the CRC fails or it is
// not addressed to us (pass dst/net as 0xFFFF/0 to skip the address check).
size_t srrf_parse(
    const uint8_t* in,
    size_t inlen,
    uint16_t expect_dst,
    uint8_t expect_net,
    uint8_t* type,
    uint16_t* src,
    uint8_t* seq,
    uint8_t* out,
    size_t outcap);

// CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflect, xorout 0.
uint16_t srrf_crc16(const uint8_t* p, size_t n);
