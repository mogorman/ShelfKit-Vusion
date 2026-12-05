#include "shelflink_rf.h"

uint16_t srrf_crc16(const uint8_t* p, size_t n) {
    // CRC-16/ANSI as the firmware's crc_crc16 (Shared/sdk/libmf crc16ansi):
    // reflected poly 0x8001, init 0xFFFF, no xorout. Matches
    // axradio_framing_append_crc / _check_crc in axradio/config.c.
    uint16_t c = 0xFFFF;
    for(size_t i = 0; i < n; i++) {
        c = (uint16_t)(c ^ p[i]);
        for(int b = 0; b < 8; b++)
            c = (c & 1) ? (uint16_t)(c >> 1) ^ 0xA001 : (uint16_t)(c >> 1);
    }
    return c;
}

size_t srrf_build(
    uint8_t* o,
    uint8_t type,
    uint8_t flags,
    uint16_t src,
    uint16_t dst,
    uint8_t net,
    uint8_t seq,
    const uint8_t* pl,
    size_t plen) {
    if(plen > SRRF_MAX_PAYLOAD)
        return 0;

    size_t i = 0;
    for(int k = 0; k < SRRF_PREAMBLE_BYTES; k++)
        o[i++] = SRRF_PREAMBLE_BYTE;
    o[i++] = SRRF_SYNC0;
    o[i++] = SRRF_SYNC1;
    o[i++] = SRRF_SYNC2;
    o[i++] = SRRF_SYNC3;

    size_t after_len = 3 + (SRRF_HDR + plen); // address + shelflink header + payload
    if(SRRF_LEN_INCLUDES_CRC)
        after_len += 2;
    if(after_len > 0xFF)
        return 0;

    size_t body = i; // CRC starts here: [LEN][addr][frame]
    o[i++] = (uint8_t)after_len; // LEN (packet byte 0)
    o[i++] = (uint8_t)(dst & 0xFF);
    o[i++] = (uint8_t)(dst >> 8);
    o[i++] = net;
    o[i++] = (uint8_t)((SRRF_VERSION << 4) | (type & 0x0F));
    o[i++] = flags;
    o[i++] = (uint8_t)(src & 0xFF);
    o[i++] = (uint8_t)(src >> 8);
    o[i++] = seq;
    for(size_t k = 0; k < plen; k++)
        o[i++] = pl[k];

    // Inverted CRC-16/CCITT over [LEN][addr][frame], low byte first - the
    // exact append in axradio/config.c (axradio_framing_append_crc).
    uint16_t c = srrf_crc16(&o[body], (size_t)(i - body));
    o[i++] = (uint8_t)~(c & 0xFF);
    o[i++] = (uint8_t)~(c >> 8);
    return i;
}

size_t srrf_parse(
    const uint8_t* in,
    size_t inlen,
    uint16_t expect_dst,
    uint8_t expect_net,
    uint8_t* type,
    uint16_t* src,
    uint8_t* seq,
    uint8_t* out,
    size_t outcap) {
    if(inlen < 1 + 3 + SRRF_HDR + 2)
        return 0;
    size_t len = in[0];
    size_t frame = (len >= 3) ? len - 3 : 0; // frame = header + payload
    if(SRRF_LEN_INCLUDES_CRC && frame >= 2)
        frame -= 2;
    if(frame < SRRF_HDR)
        return 0;
    size_t payload = frame - SRRF_HDR;
    if(payload > SRRF_MAX_PAYLOAD)
        return 0;
    size_t total = 1 + 3 + frame + 2; // LEN + addr + frame + 2 CRC
    if(inlen < total)
        return 0;

    // CRC residue check, exactly as axradio_framing_check_crc: over the whole
    // [LEN..CRC] the CCITT-FALSE must equal 0xB001.
    if(srrf_crc16(in, total) != 0xB001)
        return 0;

    // address at in[1..3]
    uint16_t dst = (uint16_t)in[1] | ((uint16_t)in[2] << 8);
    uint8_t net = in[3];
    if(expect_dst != 0xFFFF && dst != expect_dst)
        return 0;
    if(expect_net != 0 && net != expect_net)
        return 0;

    const uint8_t* f = in + 4;
    if((f[0] >> 4) != SRRF_VERSION) // high nibble is the version
        return 0;
    if(type)
        *type = *f & 0x0F;
    if(src)
        *src = (uint16_t)f[2] | ((uint16_t)f[3] << 8);
    if(seq)
        *seq = f[4];
    if(out && outcap >= payload)
        for(size_t k = 0; k < payload; k++)
            out[k] = f[5 + k];
    return payload;
}
