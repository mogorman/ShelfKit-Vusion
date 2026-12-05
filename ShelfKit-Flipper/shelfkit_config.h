#pragma once

#include <furi_hal_gpio.h>
#include <furi_hal_serial_types.h>
#include <furi_hal_resources.h>

// ---------------------------------------------------------------------------
// USB-CDC uplink to the server
//
// The Flipper's USB-C port is a CDC serial device. The server points its hub
// pane at that port and speaks the hub protocol over it; the app shuttles every
// byte to the expansion UART (and back) below. `if_num` is the CDC data
// interface this app claims: 0 is the primary serial (the Flipper console). If
// the host exposes it on a different index, change it here.
// ---------------------------------------------------------------------------
#define SHELFKIT_CDC_IF 0

// ---------------------------------------------------------------------------
// UART
//
// The Flipper's main USART. Its TX/RX are the expansion-connector pins PB6 /
// PB7 (connector #13 / #14); the serial HAL owns those pins, so we only pick
// the port id. Wiring: PB6 -> board RX (PB5), PB7 <- board TX (PB4), crossed.
// ---------------------------------------------------------------------------
#define SHELFKIT_SERIAL_ID FuriHalSerialIdUsart

// ---------------------------------------------------------------------------
// Control pins (expansion connector)
//
// Two plain GPIOs drive the AX8052's BOOT and RESET. Confirm these against
// your harness -- each is a one-line change. Clean options (no SPI/PWM use):
//   gpio_ext_pc1 (#15), gpio_ext_pc0 (#16), gpio_ext_pc3 (#7), gpio_ext_pb2
//   (#6, = STM32 NRST). Avoid PA4/PA6/PA7 (#2/#3/#4, SPI/PWM) and PB3 (#5, SPI).
// ---------------------------------------------------------------------------
#define SHELFKIT_BOOT_PIN (&gpio_ext_pc1)
#define SHELFKIT_RESET_PIN (&gpio_ext_pc0)

// Active levels -- board/adapter dependent. Flip one (or both) if the AX8052
// does not enter its serial bootloader. Defaults follow the PC flasher recipe.
#define SHELFKIT_BOOT_ACTIVE 1  // AX8052 PB3: HIGH at reset -> serial bootloader
#define SHELFKIT_RESET_ACTIVE 0 // AX8052 nRST: LOW -> reset

// ---------------------------------------------------------------------------
// Bauds
// ---------------------------------------------------------------------------
#define SHELFKIT_HUB_BAUD 115200  // hub command console + tag log
#define SHELFKIT_BOOT_BAUD 38400  // AX8052 serial bootloader

// ---------------------------------------------------------------------------
// Enter-boot timing (ms): hold nRST active while BOOT is strapped, then settle.
// ---------------------------------------------------------------------------
#define SHELFKIT_BOOT_PULSE_MS 100
#define SHELFKIT_BOOT_SETTLE_MS 100

// ---------------------------------------------------------------------------
// Intel-HEX images to flash live here on the Flipper's storage.
// ---------------------------------------------------------------------------
#define SHELFKIT_HEX_DIR "/shelfkit"
