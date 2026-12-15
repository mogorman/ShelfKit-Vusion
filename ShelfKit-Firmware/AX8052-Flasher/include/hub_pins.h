#ifndef HUB_PINS_H
#define HUB_PINS_H
// CC1101 sub-GHz radio wiring for the ESP32-S3 hub.
//
// The radio path is independent of the AX8052 debug-port bridge (ax_pins.h) and
// the bootloader UART bridge; these pins must not overlap those. On the
// quad-PSRAM DevKitC the flash bus (26-32), USB (19/20), straps (0/3/45/46) and
// the bridge pins (1/3/4/5/7/33/34/37/38) stay free.
//
// The radio runs on FSPI (SPI2). GDO0 is the packet-ready output: it pulses
// high when the RX FIFO has hit its threshold, so the ESP32 services it on an
// edge/level check. GDO2 is used for MODE_STATUS (debug). No hardware reset
// pin is wired - the driver uses the CC1101's SPI soft-reset command (SRES).
//
// Change only this block to re-wire.
#ifdef BOARD_T_EMBED
// LilyGO T-Embed CC1101: the onboard CC1101, its power rail and its 868/915
// band-select switches. The chip has no power until kC1101Power is driven high,
// so it must be set before any SPI access; SW1 low + SW0 high selects the
// 868.3 MHz band (see cc1101.cpp, where these are driven before the radio is
// touched). SPI pins match the board's internal CC1101 wiring.
static const int kC1101Sck   = 11;
static const int kC1101Miso  = 10;
static const int kC1101Mosi  = 9;
static const int kC1101Csn   = 12;   // EN, active low
static const int kC1101Gdo0  = 3;    // DATA_READY / RX done
static const int kC1101Gdo2  = 38;   // MODE_STATUS (debug)
static const int kC1101Sw1   = 47;   // band select: 868 MHz = low
static const int kC1101Sw0   = 48;   // band select: 868 MHz = high
static const int kC1101Power = 15;   // CC1101 power rail: HIGH before SPI
// The T-Embed shares one SPI bus (9/10/11) between the CC1101, the LCD and the
// SD card. Their chip selects must be driven high or they contend on MISO and
// the CC1101 reads back garbage / is not detected.
static const int kDisplayCs  = 41;   // LCD CS, active low
static const int kSdCardCs   = 13;   // TF card CS, active low
// Optional onboard nRF24 shares the same SPI bus: CS=44, CE=43. Hold CS high and
// CE low so it never drives MISO while we talk to the CC1101.
static const int kNRF24Cs    = 44;
static const int kNRF24Ce    = 43;
#else
// Quad-PSRAM DevKitC wiring (the original hub bench board).
static const int kC1101Sck   = 11;
static const int kC1101Miso  = 12;
static const int kC1101Mosi  = 13;
static const int kC1101Csn   = 14;   // EN, active low
static const int kC1101Gdo0  = 16;   // DATA_READY / RX done
static const int kC1101Gdo2  = 17;   // MODE_STATUS (debug)
#endif

// SPI clock. The CC1101 tops out at 10 MHz; 8 MHz leaves margin.
#define C1101_SPI_HZ 8000000UL

#endif
