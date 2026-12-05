#include "shelfkit_subghz.h"

#include <furi.h>
#include <furi_hal.h>
#include <furi_hal_subghz.h>
#include <lib/subghz/devices/cc1101_configs.h>

#include <string.h>

#define SKZ_FREQ_HZ 868300000u // shelflink carrier (868.300 MHz), in CC1101 range

// CC1101 register set for the shelflink profile: 2-FSK, 100 kbit/s, 25 kHz
// deviation. The mode, state-machine, AGC and frequency-synth registers are the
// standard CC1101 2-FSK values; the FIVE modulation registers (MDMCFG3..0 and
// DEVIATN) are the shelflink-specific ones and the only thing a blink test on a
// real tag can confirm.
//
// The 100 kbit/s data rate is the 24-bit value DR where
//   100000 = 0.016 * (1 + DR/2^23) * 26e6   =>   DR = 0x9EC780
// split across MDMCFG2[4:0]=DR[23:19], MDMCFG1[7:0]=DR[18:11],
// MDMCFG0[7:3]=DR[10:6]; DEVIATN encodes the 25 kHz shift.
// ponytail: these four bytes are the RF-tunable core. If a tag won't blink,
// adjust here first; everything else is standard. The tag is the only authority.
#define SKZ_MDMCFG3 0x01 // 000 01 000: RX_BW_FM=000, MOD_FORMAT=01 (2-FSK)
#define SKZ_MDMCFG2 0x37 // DR[23:19]=01101  => data-rate top
#define SKZ_MDMCFG1 0x0C // DR[18:11]=00001100 => data-rate mid
#define SKZ_MDMCFG0 0x10 // DR[10:6]=00001    => data-rate low
#define SKZ_DEVIATN 0x34 // ~25 kHz 2-FSK deviation

static bool skz_ready;

static const uint8_t skz_cc1101_100k_25k[] = {
    // 0x00..0x09
    0x09, // IOCFG2
    0x0E, // IOCFG1  (GDO1: sync_word_valid)
    0x06, // IOCFG0  (GDO0: carrier_sense)
    0x00, // FIFOTHR
    0x16, // SYNC1   (16-bit HW sync; unused for raw FIFO TX, kept for RX)
    0xC7, // SYNC0
    0x00, // PKTLEN  (0 = variable length)
    0x08, // PKTCTRL1: ENPTX(1) raw-FIFO TX, no auto flush
    0x04, // PKTCTRL0: preamble 16-bit, whitening off
    0x00, // ADDR    (no HW address filter; the tag's AX5043 filters on its own)
    // 0x0A..0x0F frequency (set by furi_hal_subghz_set_frequency; base below)
    0x00, // CHANNR
    0x01, // FSCTRL1 (XTAL = 26 MHz)
    0x00, // FSCTRL0
    0x6A, // FREQ2
    0x65, // FREQ1
    0x57, // FREQ0
    // 0x10..0x15 modulation / data rate / deviation
    0x03, // MDMCFG4: DC-AW off, RX_BW_MMAN=011
    SKZ_MDMCFG3,
    SKZ_MDMCFG2,
    SKZ_MDMCFG1,
    SKZ_MDMCFG0,
    SKZ_DEVIATN,
    // 0x16..0x1A state machine / bit sync
    0x18, // MCSM2: RX_OFF->TX on end of TX, TX->RX_OFF on idle
    0x07, // MCSM1: RX->TX on valid sync
    0x13, // MCSM0: FS_AUTOCAL on, RX->RX on invalid
    0x1D, // FOCCFG
    0x2D, // BSCFG
    // 0x1B..0x1D AGC
    0x03, // AGCCTRL2
    0x40, // AGCCTRL1
    0x30, // AGCCTRL0
    // 0x1E..0x21
    0x87, // WOREVT1
    0x00, // WOREVT0
    0xF3, // WORCTRL
    0xE7, // FREND1
    // 0x22..0x28
    0x55, // FREND0 (TX power)
    0x18, // FSCAL3
    0x70, // FSCAL2
    0xF0, // FSCAL1
    0x06, // FSCAL0
    0x11, // RCCTRL1
    0x5C, // RCCTRL0
    // 0x29..0x2E
    0x03, // FSTEST
    0x00, // PTEST
    0x00, // AGCTEST
    0x0C, // TEST2
    0x77, // TEST1
    0x1A, // TEST0
};

bool skz_up(void) {
    return skz_ready;
}

bool skz_init(void) {
    skz_ready = false;
    // No furi_hal_subghz_init() - it is gated from external apps; the firmware
    // already brings the CC1101 up. Loading a preset + setting the carrier is enough.
    furi_hal_subghz_load_custom_preset(skz_cc1101_100k_25k);
    if(!furi_hal_subghz_set_frequency_and_path(SKZ_FREQ_HZ))
        return false;
    skz_ready = true;
    return true;
}

void skz_deinit(void) {
    skz_ready = false;
    furi_hal_subghz_sleep();
}

bool skz_tx(
    uint8_t type,
    uint8_t flags,
    uint16_t dst,
    uint8_t seq,
    const uint8_t* payload,
    size_t len) {
    if(!skz_ready)
        return false;
    uint8_t frame[SRRF_MAX_LEN];
    size_t n = srrf_build(frame, type, flags, 0x0001 /*hub*/, dst, SKZ_NET, seq, payload, len);
    if(!n)
        return false;
    furi_hal_subghz_write_packet(frame, (uint8_t)n);
    furi_hal_subghz_tx();
    return true;
}
