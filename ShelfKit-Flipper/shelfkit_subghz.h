#pragma once

#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

#include "shelflink_rf.h"

// The Flipper's internal CC1101, driven in the shelflink 2-FSK profile
// (868.3 MHz, 100 kbit/s, 25 kHz deviation) so a tag's AX5043 can demodulate
// it. TX is raw-FIFO: the exact on-air bytes (preamble..crc) from shelflink_rf
// are written straight to the FIFO and transmitted, so the framing is byte-
// identical to the AX8052 hub's.
//
// On-air interop is the part only a real tag can confirm; the CC1101 data-rate
// and deviation registers (skz_cc1101_100k_25k below) are the on-device-tuned
// piece. A blink test (SM_OP_BLINK to a real tag) is the fastest check.

#define SKZ_NET 0 // the shared fleet network id (SL_NODE_HUB lives in the low 16 bits)

// Bring the radio up in the shelflink profile. Returns false if the CC1101
// isn't present / the frequency is out of range.
bool skz_init(void);
void skz_deinit(void);

// Transmit one shelflink frame addressed to `dst` over the CC1101. `src` is the
// hub's own node id (SL_NODE_HUB). Returns false if the frame would not fit.
bool skz_tx(
    uint8_t type,
    uint8_t flags,
    uint16_t dst,
    uint8_t seq,
    const uint8_t* payload,
    size_t len);

// True once the CC1101 is up (init succeeded).
bool skz_up(void);
