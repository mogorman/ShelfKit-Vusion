#ifndef AX_PINS_H
#define AX_PINS_H

// ESP32-S3-DevKitC-1 wiring. Change only this block.
// Strap pins (0, 3, 45, 46), USB (19, 20) and the module flash bus stay free.
// Share GND with the tag. Do not feed the tag from USB 5 V.
// OE is active low: the pin level is high when the data driver is released.

#ifdef BOARD_T_EMBED
// LilyGO T-Embed CC1101: no AX8052 debug port is wired, so the bit-bang pins
// map to free (unconnected) GPIOs and the existing pinMode/digitalWrite calls
// are harmless. The exposed UART header (43/44) is the real serial bridge.
// 19/20 (USB), 26-32 (flash) and 35-37 (OPI PSRAM) stay free. BOOT aliases a
// debug pin; both are unconnected and never driven on the hub path.
static const int kPinClk = 22;
static const int kPinDataOut = 23;
static const int kPinDataIn = 24;
static const int kPinOe = 25;
static const int kPinResetN = 34;
static const int kPinDbgEn = 33;
static const int kPinBoot = 22;      // alias; unconnected, never used on the hub path
static const int kPinUartTxd = 43;   // exposed UART header (real)
static const int kPinUartRxd = 44;   // exposed UART header (real)
#else
static const int kPinClk = 37;
static const int kPinDataOut = 4;
static const int kPinDataIn = 33;
static const int kPinOe = 7;
static const int kPinResetN = 34;
static const int kPinDbgEn = 38;

// Bootloader UART0 bridge: BOOT plus the console relay to the AX8052. Wire these
// only to use the `uart` command; the debug-port paths above do not need them.
// TX/RX ride the board's UART0 header (43/44), free because the console is
// USB-CDC; BOOT uses 36, free on this quad-PSRAM board (octal would take 33-37).
static const int kPinBoot = 1;
static const int kPinUartTxd = 3;
static const int kPinUartRxd = 5;
#endif

// Half-period of DBG_CLK. The link is synchronous. 4 us (125 kHz) is the safe
// default; the build environments go faster (1.25 us/400 kHz is the fastest
// that runs clean; 1 us/500 kHz still desyncs). AX_CLOCK_HALF_NS overrides the
// microsecond value for sub-microsecond steps.
#ifndef AX_CLOCK_HALF_US
#define AX_CLOCK_HALF_US 4
#endif
#ifndef AX_CLOCK_HALF_NS
#define AX_CLOCK_HALF_NS (AX_CLOCK_HALF_US * 1000)
#endif
static const int kClockHalfUs = AX_CLOCK_HALF_US;
static const int kClockHalfNs = AX_CLOCK_HALF_NS;

// Active-low OE: released driver -> pin high, driving -> pin low.
inline int ax_oe_pin_level(int release) { return release ? 1 : 0; }

#endif
