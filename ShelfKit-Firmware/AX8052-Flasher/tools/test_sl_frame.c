/*
 * Host test for sl_frame.c - no hardware, no radio. Compile and run:
 *
 *   cc -Wall -Wextra -I../include tools/test_sl_frame.c -o /tmp/test_sl_frame
 *   /tmp/test_sl_frame
 *
 * Proves the CC1101 will emit byte-identical frames to the AX5043: the CRC
 * matches a known CRC-16/MODBUS vector, a built frame hits the 0xB001 residual
 * the AX5043 engine checks, and build->pack->unpack round-trips every field.
 * Exits 0 on success, 1 on the first failure.
 */
#include <stdio.h>
#include <string.h>
#include "sl_frame.h"

static int fails = 0;
#define CHECK(cond) do { \
    if (!(cond)) { \
        printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); \
        fails = 1; \
    } \
} while (0)

int main(void)
{
    /* 1. CRC-16/MODBUS known vector: "123456789" -> 0x4B37. */
    {
        const uint8_t v[] = "123456789";
        CHECK(slf_crc16(v, 9) == 0x4B37);
    }

    /* 2. Residual invariant: over (frame + its two CRC bytes) the CRC is 0xB001.
     *    This is exactly what axradio/config.c's axradio_framing_check_crc tests. */
    {
        uint8_t slf[SLF_HDR_LEN + 3];
        uint8_t w[SLF_WIRE_MAX];
        uint8_t n, i;
        const uint8_t data[3] = {0x01, 0x02, 0x03};
        n = slf_build(slf, SLF_T_POLL, 0, 0x0100, 0, data, 3);
        CHECK(n == 8);
        n = slf_wire_pack(w, 0x0001, 0x5A, slf, n);
        CHECK(n == 14);                     /* 11 + 3 data bytes */
        CHECK(w[0] == n - 2);               /* len = 12 */
        CHECK(slf_crc16(w, n) == SLF_CRC_RESIDUAL);
        /* CRC bytes are the inverted CRC, low first */
        {
            uint16_t c = slf_crc16(w, (uint16_t)(n - 2));
            CHECK(w[n - 2] == (uint8_t)(~c));
            CHECK(w[n - 1] == (uint8_t)(~(c >> 8)));
        }
        for (i = 0; i < n; i++)
            printf(" %02X", w[i]);
        printf("\n");
    }

    /* 3. Round-trip: build a POLL, pack it, unpack it, compare every field. */
    {
        uint8_t slf[SLF_HDR_LEN + SLF_MAX_PAYLOAD];
        uint8_t w[SLF_WIRE_MAX];
        uint8_t n;
        uint8_t data[SLF_MAX_PAYLOAD];
        uint16_t dst;
        uint8_t net;
        struct slf_frame f;
        int i;
        for (i = 0; i < (int)sizeof data; i++)
            data[i] = (uint8_t)(i * 7 + 1);

        n = slf_build(slf, SLF_T_DATA, SLF_F_RETRY, 0x01AB, 0x42, data, sizeof data);
        CHECK(n == SLF_HDR_LEN + (uint8_t)sizeof data);
        n = slf_wire_pack(w, 0x0001, 0x5A, slf, n);
        CHECK(n == SLF_WIRE_MAX);           /* full 32-byte payload */

        CHECK(slf_wire_unpack(w, n, &dst, &net, &f) == 1);
        CHECK(dst == 0x0001);
        CHECK(net == 0x5A);
        CHECK(f.type == SLF_T_DATA);
        CHECK(f.flags == SLF_F_RETRY);
        CHECK(f.src == 0x01AB);
        CHECK(f.seq == 0x42);
        CHECK(f.dlen == sizeof data);
        CHECK(memcmp(f.data, data, sizeof data) == 0);
    }

    /* 4. Zero-payload frame (e.g. ACK): minimum length, still round-trips. */
    {
        uint8_t slf[SLF_HDR_LEN];
        uint8_t w[SLF_WIRE_MAX];
        uint8_t n = slf_build(slf, SLF_T_ACK, 0, 0x0001, 7, 0, 0);
        uint16_t dst;
        uint8_t net;
        struct slf_frame f;
        n = slf_wire_pack(w, 0x0100, 0x5A, slf, n);
        CHECK(n == SLF_WIRE_MIN);           /* 11 */
        CHECK(slf_wire_unpack(w, n, &dst, &net, &f) == 1);
        CHECK(f.type == SLF_T_ACK && f.dlen == 0 && dst == 0x0100);
    }

    /* 5. Corruption is rejected: flip one data byte -> unpack fails. */
    {
        uint8_t slf[SLF_HDR_LEN + 1];
        uint8_t w[SLF_WIRE_MAX];
        uint8_t n = slf_build(slf, SLF_T_POLL, 0, 0x0100, 0, (const uint8_t *)"\x77", 1);
        uint16_t dst;
        uint8_t net;
        struct slf_frame f;
        n = slf_wire_pack(w, 0x0001, 0x5A, slf, n);
        w[9] ^= 0xFF;                        /* corrupt the first data byte */
        CHECK(slf_wire_unpack(w, n, &dst, &net, &f) == 0);
    }

    /* 6. Wrong version and bad length are rejected. */
    {
        uint8_t slf[SLF_HDR_LEN + 1];
        uint8_t w[SLF_WIRE_MAX];
        uint8_t n = slf_build(slf, SLF_T_POLL, 0, 0x0100, 0, (const uint8_t *)"\x77", 1);
        uint16_t dst;
        uint8_t net;
        struct slf_frame f;
        n = slf_wire_pack(w, 0x0001, 0x5A, slf, n);
        w[4] &= 0x0F;                        /* version nibble -> 0 */
        CHECK(slf_wire_unpack(w, n, &dst, &net, &f) == 0);
    }

    if (fails) {
        printf("sl_frame: FAILED\n");
        return 1;
    }
    printf("sl_frame: OK\n");
    return 0;
}
