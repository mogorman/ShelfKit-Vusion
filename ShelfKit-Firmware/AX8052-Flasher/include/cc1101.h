#ifndef CC1101_H
#define CC1101_H
//
// cc1101.h - CC1101 sub-GHz radio driver for the ShelfKit hub.
//
// Built on RadioLib (the library the LilyGO T-Embed CC1101 examples use), so
// the SPI framing, register map and command strobes are the known-good ones.
// Only the ShelfKit-specific PHY and framing are ours: 2-FSK, 868.300 MHz,
// 25 kHz deviation, 100 kbit/s, 32-bit sync CC AA CC AA (30/32 repeated),
// no hardware CRC.
//
// The AX5043 tags use Raw Pattern Match framing:
//   preamble (0x7E...) | sync CC AA CC AA | len | 3-byte addr | slf | CRC16
// The CC1101's own hardware CRC-16 differs, so CRC stays off and the frame is
// verified in software (sl_frame.c). The length byte counts itself + address +
// payload, not the two CRC bytes.
//
// RX captures a fixed 64-byte slot after the sync word and parses the real
// frame as the leading (len + 2) bytes; the AX5043 sends fewer than 64 bytes, so
// the rest of the slot is receiver noise and is ignored. This avoids both the
// CC1101 variable-length off-by-CRC problem and waiting forever for a fixed
// 43-byte frame that a short POLL never fills.
//
// API is synchronous and polled (no interrupts); call pollFrame() from the hub
// main loop.
//
#include <stdint.h>

// Size of the post-sync capture slot. Max real frame after sync is 45 bytes
// (len 43 + 2 CRC), so 64 leaves margin and fits the CC1101 64-byte FIFO.
#define C1101_PKTLEN 64

namespace cc1101 {

// Bring the radio up: board power/band select, SPI, RadioLib init, then the
// ShelfKit PHY overrides. Returns false if the chip did not answer.
bool begin();

// Chip ids (from VERSION 0x31 and PARTNUM 0x30); 0 if the radio is down.
uint8_t partNumber();
uint8_t version();

// Bit-banged SPI read of PARTNUM/VERSION directly on the raw pins, independent
// of RadioLib. Call before begin() to distinguish a dead chip/wire from a
// RadioLib SPI setup problem.
void bitbangProbe(uint8_t* part, uint8_t* ver);

// Idle MISO line probe: with CS high, read the MISO pin under INPUT_PULLUP and
// INPUT_PULLDOWN. 10 = floating (chip not driving), 00 = stuck low, 11 = high.
void lineProbe(int* pu, int* pd);

// RadioLib status from the last begin(); 0 (RADIOLIB_ERR_NONE) when it worked.
int16_t lastError();

// True if an XL9555 expander (T-Embed CC1101 Plus) drives the RF switch.
bool hasXl9555();

// Hardware carrier-sense event count (GDO2), independent of demod/sync.
uint32_t carrierEvents();

// Non-blocking: if a complete 64-byte post-sync capture slot is ready, copy it
// into buf (capacity >= C1101_PKTLEN) and return C1101_PKTLEN; otherwise 0.
int pollFrame(uint8_t *buf, int cap);

// Transmit one already-packed wire frame (len <= 43, CRC included) preceded by
// the AX5043 preamble/sync. Re-enters RX when done. Returns true on completion.
bool sendFrame(const uint8_t *frame, uint8_t len);

// Most recent RSSI raw value (see RadioLib's getRSSI for dBm conversion).
int8_t lastRssi();
// Live channel RSSI in dBm (for the bring-up watch).
int8_t rssiNow();

// Radio diagnostics: RX FIFO depth and MARCSTATE. Read around a capture to see
// whether the radio is locking sync (PKTSTATUS/SFD) and where it is.
uint8_t fifoStat();
uint8_t marcStatus();
uint8_t pktStatus();

// One-line config/state dump (frequency, modem, packet, MARCSTATE, RSSI, switch
// and power pin levels) for bring-up.
void diag(char* out, size_t cap);

// Bring-up sweep controls: set the antenna switch pins (T-Embed GPIO47/48) and
// retune; xtal27 programs the FREQ word for a 27 MHz crystal instead of 26 MHz.
void setSwitches(uint8_t sw1, uint8_t sw0);
bool setTune(float mhz, bool xtal27);
bool setSync(uint8_t s1, uint8_t s0, uint8_t mode);
bool setModulation(uint8_t m);
bool setRxTuning(uint8_t bscfg, uint8_t foccfg, bool dc_off);
bool setFreqOffset(int8_t offset);

// Blocking: strongest RSSI (dBm) seen over `ms` of fast polling.
int8_t sampleRssiPeak(uint32_t ms);

// Sync-disabled raw demod capture (for bring-up); returns bytes copied.
int rawCapture(uint8_t* out, int cap);

// Sync-disabled raw BIT capture via synchronous serial GDO0/GDO2.
int rawBits(uint8_t* out, int maxbytes);

}  // namespace cc1101

#endif
