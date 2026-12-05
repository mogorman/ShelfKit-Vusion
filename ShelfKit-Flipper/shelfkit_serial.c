#include "shelfkit_serial.h"
#include "shelfkit_config.h"

#include <furi.h>
#include <furi_hal.h>
#include <expansion/expansion.h>
#include <core/common_defines.h>
#include <string.h>

// Runs in the serial RX interrupt. Single producer into the ring; the app
// thread is the only consumer. We drain every pending byte and drop (rather
// than block) once the ring is full, so the ISR always returns fast.
static void shelfkit_serial_on_rx(
    FuriHalSerialHandle* handle,
    FuriHalSerialRxEvent event,
    void* context) {
    ShelfKitSerial* s = context;
    if(event & FuriHalSerialRxEventData) {
        while(furi_hal_serial_async_rx_available(handle)) {
            uint8_t b = furi_hal_serial_async_rx(handle);
            size_t next = (s->head + 1) % SHELFKIT_SERIAL_RING;
            if(next == s->tail) break; // full: drop, do not block the ISR
            s->ring[s->head] = b;
            s->head = next;
        }
    }
}

// The Flipper uses the same USART for expansion-module port detection; take it
// off the line while we own the serial, and hand it back on deinit.
static void shelfkit_expansion(bool enable) {
    Expansion* exp = furi_record_open(RECORD_EXPANSION);
    if(!exp)
        return;
    if(enable)
        expansion_enable(exp);
    else
        expansion_disable(exp);
    furi_record_close(RECORD_EXPANSION);
}

void shelfkit_serial_init(ShelfKitSerial* s, uint32_t baud) {
    memset(s, 0, sizeof(*s));
    shelfkit_expansion(false);

    s->handle = furi_hal_serial_control_acquire(SHELFKIT_SERIAL_ID);
    furi_assert(s->handle);

    furi_hal_serial_init(s->handle, baud);
    furi_hal_serial_configure_framing(
        s->handle, FuriHalSerialDataBits8, FuriHalSerialParityNone, FuriHalSerialStopBits1);
    furi_hal_serial_async_rx_start(s->handle, shelfkit_serial_on_rx, s, false);

    s->baud = baud;
    s->open = true;
}

void shelfkit_serial_deinit(ShelfKitSerial* s) {
    if(!s->open)
        return;
    furi_hal_serial_async_rx_stop(s->handle);
    furi_hal_serial_deinit(s->handle);
    furi_hal_serial_control_release(s->handle);
    shelfkit_expansion(true);

    s->handle = NULL;
    s->open = false;
    s->head = s->tail = 0;
}

void shelfkit_serial_set_baud(ShelfKitSerial* s, uint32_t baud) {
    if(!s->open)
        return;
    furi_hal_serial_set_br(s->handle, baud);
    s->baud = baud;
}

void shelfkit_serial_send(ShelfKitSerial* s, const uint8_t* data, size_t len) {
    if(!s->open)
        return;
    furi_hal_serial_tx(s->handle, data, len);
    furi_hal_serial_tx_wait_complete(s->handle);
}

void shelfkit_serial_send_str(ShelfKitSerial* s, const char* str) {
    shelfkit_serial_send(s, (const uint8_t*)str, strlen(str));
}

void shelfkit_serial_send_line(ShelfKitSerial* s, const char* line) {
    shelfkit_serial_send(s, (const uint8_t*)line, strlen(line));
    shelfkit_serial_send(s, (const uint8_t*)"\n", 1);
}

size_t shelfkit_serial_available(const ShelfKitSerial* s) {
    size_t h = s->head, t = s->tail, n = 0;
    while(t != h) {
        n++;
        t = (t + 1) % SHELFKIT_SERIAL_RING;
    }
    return n;
}

size_t shelfkit_serial_read(ShelfKitSerial* s, uint8_t* out, size_t max) {
    size_t n = 0;
    while(n < max && s->tail != s->head) {
        out[n++] = s->ring[s->tail];
        s->tail = (s->tail + 1) % SHELFKIT_SERIAL_RING;
    }
    return n;
}

bool shelfkit_serial_read_line(ShelfKitSerial* s, char* out, size_t out_size, uint32_t timeout_ms) {
    size_t len = 0;
    for(uint32_t t = 0; t < timeout_ms; t++) {
        uint8_t b;
        while(shelfkit_serial_read(s, &b, 1)) {
            if(b == '\n' || b == '\r') {
                out[len < out_size ? len : out_size - 1] = '\0';
                return true;
            }
            if(len + 1 < out_size)
                out[len++] = (char)b;
        }
        if(len) {
            out[len] = '\0';
            return true; // data, but no newline yet
        }
        furi_delay_ms(1);
    }
    out[0] = '\0';
    return false;
}
