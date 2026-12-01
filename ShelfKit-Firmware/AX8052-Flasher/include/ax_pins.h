#ifndef AX_PINS_H
#define AX_PINS_H

// ESP32-S3-DevKitC-1 wiring. Change only this block.
// Strap pins (0, 3, 45, 46), USB (19, 20) and the module flash bus stay free.
// Share GND with the tag. Do not feed the tag from USB 5 V.
// OE is active low: the pin level is high when the data driver is released.

static const int kPinClk = 4;
static const int kPinDataOut = 5;
static const int kPinDataIn = 6;
static const int kPinOe = 7;
static const int kPinResetN = 15;
static const int kPinDbgEn = 16;

// Bootloader UART0 bridge: BOOT plus the console relay to the AX8052. Wire these
// only to use the `uart` command; the debug-port paths above do not need them.
// TX/RX ride the board's UART0 header (43/44), free because the console is
// USB-CDC; BOOT uses 36, free on this quad-PSRAM board (octal would take 33-37).
static const int kPinBoot = 36;
static const int kPinUartTxd = 43;
static const int kPinUartRxd = 44;

// Half-period of DBG_CLK. The link is synchronous. 4 us per half (125 kHz) leaves
// sampling margin for the tag wiring; 2 us (250 kHz) glitched on real boards.
// Override with -DAX_CLOCK_HALF_US=3 to try a faster clock on a good rig.
#ifndef AX_CLOCK_HALF_US
#define AX_CLOCK_HALF_US 4
#endif
static const int kClockHalfUs = AX_CLOCK_HALF_US;

// Active-low OE: released driver -> pin high, driving -> pin low.
inline int ax_oe_pin_level(int release) { return release ? 1 : 0; }

#endif
