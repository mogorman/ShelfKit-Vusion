/**
 * @file crc.c
 * @brief App-side crc_crc16: the libmf one is table-driven (512 B of CODE)
 *
 * The vendor engine's radio framing calls crc_crc16 (libmfcrc.h); letting it
 * come from libmf links crc16b.obj plus the 512-byte crc_crc16_table. This
 * bitwise form computes the identical values - verified entry-by-entry
 * against libmf's own table (Shared/sdk/libmf/source/crc16table.c,
 * reflected polynomial 0xA001) and fuzzed on the host against the
 * table-driven reference - so those library members are never pulled in.
 * The hub runs the same function from this file; both ends of a frame
 * compute the same CRC by construction.
 *
 * Not overridden on purpose: crc_crc8ccitt_msb. It is called by flashcal.c
 * to check the flash calibration sector, but flashcal ALSO walks
 * crc_crc8ccitt_msbtable in hand-written inline assembly (flashcal.c,
 * "mov dptr,#_crc_crc8ccitt_msbtable"), so the 256 B table links as long
 * as flashcal does - an override of the C function saves nothing and costs
 * its own code. flash_apply_calibration() is called from shelfhw.c and the
 * ADC calibration it applies is what makes the battery-voltage reading
 * (SM_POLL_VDD) honest, so flashcal is not going away either.
 */

#include "libmfcrc.h"

__reentrantb uint16_t crc_crc16(const uint8_t __genericaddr *buf, uint16_t buflen, uint16_t crc) __reentrant
{
    while (buflen--) {
        uint8_t bit;

        crc ^= *buf++;
        for (bit = 0; bit < 8; bit++)
            crc = (crc & 1u) ? (uint16_t)((crc >> 1) ^ 0xA001u) : (uint16_t)(crc >> 1);
    }
    return crc;
}
