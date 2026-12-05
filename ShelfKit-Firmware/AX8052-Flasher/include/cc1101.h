#ifndef CC1101_H
#define CC1101_H
//
// cc1101.h - minimal CC1101 sub-GHz radio driver for the ShelfKit hub.
//
// Fixed PHY, chosen to be byte-compatible with the AX5043 the Vusion tags use
// (see sl_frame.h and Documentation/hub-protocol.md):
//   2-FSK, 868.300 MHz, 25 kHz deviation, 100 kbit/s, 32-bit sync word
//   CC AA CC AA, 15 dBm. Hardware CRC is OFF (the AX5043 uses a CRC-16/MODBUS
//   the CC1101 cannot produce, so sl_frame.c appends/checks the CRC in
//   software). Address matching is also done in software by the caller.
//
// Fixed-length packets: the radio captures/sends exactly C1101_PKTLEN bytes
// after the sync word. This sidesteps the CC1101/AX5043 length-byte mismatch
// (the AX5043 length byte counts itself, the CC1101's would not). Frames are
// padded to C1101_PKTLEN; the real length is carried in the frame's own
// len byte (sl_frame.c).
//
// API is synchronous and polled (no interrupts); call poll() from the hub's
// main loop.
//
#include <stdint.h>

// Air-time size of one fixed packet (max frame = 11 + 32 = 43 bytes).
#define C1101_PKTLEN 43

namespace cc1101 {

// Bring the radio up: SPI, pins, soft-reset, verify part number, program the
// PHY, and leave it listening. Returns false if the part was not found.
bool begin();

// Part number (0x42 = CC1101, 0x47 = CC1101L/CC1120). 0 = no response.
uint8_t partNumber();

// True when the RX FIFO holds a complete packet and it is ready to read.
bool rxReady();

// Read the last complete packet into buf (capacity >= C1101_PKTLEN). Returns
// the number of bytes read (C1101_PKTLEN on success, 0 if none ready). The
// radio returns to RX and the FIFO is cleared.
int readPacket(uint8_t *buf);

// Transmit one fixed-length frame: copies frame (len <= C1101_PKTLEN) into a
// zero-padded C1101_PKTLEN buffer and sends it. Returns true on TX_DONE.
bool sendFrame(const uint8_t *frame, uint8_t len);

// Most recent RSSI in dBm of the last received packet.
int8_t lastRssi();

}  // namespace cc1101

#endif
