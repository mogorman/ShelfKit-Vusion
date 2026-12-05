#include "sl_frame.h"

uint16_t slf_crc16(const uint8_t *d, uint16_t n)
{
    uint16_t crc = 0xFFFF;
    uint16_t i;
    uint8_t b;
    for (i = 0; i < n; i++) {
        b = d[i];
        crc ^= b;
        for (b = 0; b != 8; b++)
            crc = (crc & 1) ? (uint16_t)((crc >> 1) ^ 0xA001) : (uint16_t)(crc >> 1);
    }
    return crc;
}

uint8_t slf_build(uint8_t *f, uint8_t type, uint8_t flags, uint16_t src,
                  uint8_t seq, const uint8_t *data, uint8_t len)
{
    uint8_t i;
    if (len > SLF_MAX_PAYLOAD)
        return 0;
    f[0] = (uint8_t)((SLF_VERSION << 4) | (type & 0x0F));
    f[1] = flags;
    f[2] = (uint8_t)src;
    f[3] = (uint8_t)(src >> 8);
    f[4] = seq;
    for (i = 0; i < len; i++)
        f[SLF_HDR_LEN + i] = data[i];
    return (uint8_t)(SLF_HDR_LEN + len);
}

uint8_t slf_wire_pack(uint8_t *w, uint16_t dst, uint8_t net,
                      const uint8_t *slf, uint8_t slf_len)
{
    uint8_t n = (uint8_t)(4 + slf_len + 2);   /* len + addr(3) + slf + crc(2) */
    uint16_t crc;
    w[0] = (uint8_t)(4 + slf_len);            /* len counts itself + addr + slf, not crc */
    w[1] = (uint8_t)dst;
    w[2] = (uint8_t)(dst >> 8);
    w[3] = net;
    /* copy the sl frame (slf[0] is [type|ver]) into w[4..] */
    {
        uint8_t i;
        for (i = 0; i < slf_len; i++)
            w[4 + i] = slf[i];
    }
    crc = slf_crc16(w, (uint16_t)(n - 2));
    w[n - 2] = (uint8_t)(~crc);
    w[n - 1] = (uint8_t)(~(crc >> 8));
    return n;
}

int slf_wire_unpack(const uint8_t *w, uint8_t n, uint16_t *dst, uint8_t *net,
                    struct slf_frame *out)
{
    uint8_t type;
    if (n < SLF_WIRE_MIN || n > SLF_WIRE_MAX)
        return 0;
    if (w[0] != (uint8_t)(n - 2))
        return 0;
    if ((w[4] >> 4) != SLF_VERSION)
        return 0;
    type = (uint8_t)(w[4] & 0x0F);
    if (type < SLF_T_POLL || type > SLF_T_ACK)
        return 0;
    if (slf_crc16(w, n) != SLF_CRC_RESIDUAL)
        return 0;
    if (dst)
        *dst = (uint16_t)w[1] | ((uint16_t)w[2] << 8);
    if (net)
        *net = w[3];
    out->type = type;
    out->flags = w[5];
    out->src = (uint16_t)w[6] | ((uint16_t)w[7] << 8);
    out->seq = w[8];
    out->dlen = (uint8_t)(n - SLF_WIRE_MIN);
    out->data = &w[9];
    return 1;
}
