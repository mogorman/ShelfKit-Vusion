#pragma once

#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

// The Flipper's USB-CDC serial, the uplink to the server. The server points its
// hub pane at the Flipper's USB serial port and speaks the hub protocol over it;
// this owns that end of the wire. The expansion UART (shelfkit_serial) owns the
// board end; shelfkit.c shuttles bytes between the two.
typedef struct {
    uint8_t if_num;   // CDC data interface this app claims (see SHELFKIT_CDC_IF)
    bool connected;   // the host's serial driver is attached (CDC open)
} ShelfKitUsbc;

// Claim the CDC interface and register callbacks (we only care about connect
// state; rx/tx are polled).
void shelfkit_usbc_init(ShelfKitUsbc* u, uint8_t if_num);

// Release. The interface is handed back; the Flipper console resumes.
void shelfkit_usbc_deinit(ShelfKitUsbc* u);

// The host has attached its serial driver.
bool shelfkit_usbc_connected(const ShelfKitUsbc* u);

// Send toward the host, chunked to the CDC endpoint size. Returns bytes sent;
// if the host drops mid-transfer it returns what made it (the rest is dropped).
size_t shelfkit_usbc_send(ShelfKitUsbc* u, const uint8_t* data, size_t len);

// Drain up to `max` bytes from the host into `out`; returns the count (0 = none).
size_t shelfkit_usbc_receive(ShelfKitUsbc* u, uint8_t* out, size_t max);
