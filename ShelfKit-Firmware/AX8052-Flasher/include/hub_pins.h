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
static const int kC1101Sck   = 11;
static const int kC1101Miso  = 12;
static const int kC1101Mosi  = 13;
static const int kC1101Csn   = 14;   // EN, active low
static const int kC1101Gdo0  = 16;   // DATA_READY / RX done
static const int kC1101Gdo2  = 17;   // MODE_STATUS (debug)

// SPI clock. The CC1101 tops out at 10 MHz; 8 MHz leaves margin.
#define C1101_SPI_HZ 8000000UL

#endif
