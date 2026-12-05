#pragma once

#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

#include <furi_hal_serial.h>

// Ring size for the RX path. 1 KiB is plenty for a console; the ISR drops
// rather than blocks if it overflows, so a slow UI never stalls the line.
#define SHELFKIT_SERIAL_RING 1024

typedef struct {
    FuriHalSerialHandle* handle;
    uint32_t baud;
    bool open;
    uint8_t ring[SHELFKIT_SERIAL_RING];
    volatile size_t head; // written only by the RX ISR
    volatile size_t tail; // written only by the app thread
} ShelfKitSerial;

// Acquire the port, init 8N1 at `baud`, start async RX into the ring.
void shelfkit_serial_init(ShelfKitSerial* s, uint32_t baud);

// Stop RX, deinit, release the port.
void shelfkit_serial_deinit(ShelfKitSerial* s);

// Re-set the baud rate on an already-open port (console 115200 <-> boot 38400).
void shelfkit_serial_set_baud(ShelfKitSerial* s, uint32_t baud);

// Transmit `len` bytes and wait for the line to drain.
void shelfkit_serial_send(ShelfKitSerial* s, const uint8_t* data, size_t len);
void shelfkit_serial_send_str(ShelfKitSerial* s, const char* str);
void shelfkit_serial_send_line(ShelfKitSerial* s, const char* line);

// Bytes currently buffered from the line.
size_t shelfkit_serial_available(const ShelfKitSerial* s);
// Drain up to `max` buffered bytes into `out`; returns the count.
size_t shelfkit_serial_read(ShelfKitSerial* s, uint8_t* out, size_t max);
//
// Read one newline-terminated line (NUL-terminated in `out`). Returns true if a
// newline was seen within `timeout_ms`; on timeout returns true only if some
// bytes arrived. CR is dropped, LF terminates.
bool shelfkit_serial_read_line(ShelfKitSerial* s, char* out, size_t out_size, uint32_t timeout_ms);
