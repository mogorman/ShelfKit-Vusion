#ifndef HUB_H
#define HUB_H
/*
 * hub.h - the ShelfKit hub engine on the ESP32-S3, over the CC1101 radio.
 *
 * This is the CC1101 half of "the hub". It is the port of Vusion-Hub/src/main.c:
 * the same host line protocol (P / V / Q / L / S / B) and the same ShelfLink
 * request/response logic, but the radio is a CC1101 driven over SPI (cc1101.h)
 * and the byte-exact air frame + CRC live in sl_frame.c. It produces the same
 * log lines the AX8052 hub prints (POLL / RSP / SENT / PONG / banner), so the
 * ShelfKit server drives it with no changes (see ShelfKit-Server/shelfkit/
 * ws_bridge.py and hubhost.py).
 *
 * The "tag" backend (an AX8052 hub board as the radio, over UART) is a separate
 * relay in net_relay.cpp; hub.cpp is only used when the radio backend is
 * "cc1101". Selection lives in the device config (see net_relay.h).
 *
 * Everything is polled (no interrupts): call hub_loop() from the main loop;
 * feed bytes from the server with hub_feed(); pull the hub's output with
 * hub_take().
 */

#include <stdint.h>
#include <stddef.h>

// Node/network identity - must match the tags (see shelflink.h / shelf_config.h).
#define HUB_NODE_ID 0x0001u
#define HUB_NET_ID  0x5A

// Link-layer tunables, mirrored from shelflink.h (overridable at compile time).
#ifndef HUB_RSP_TIMEOUT_MS
#define HUB_RSP_TIMEOUT_MS 60    // response window for a request, from transmit
#endif
#ifndef HUB_MAX_ATTEMPTS
#define HUB_MAX_ATTEMPTS 4
#endif
#ifndef HUB_BACKOFF_MS
#define HUB_BACKOFF_MS 20
#endif

// Batch line limits, mirrored from Vusion-Hub main.c.
#define HUB_BLK_MAX_FRAMES 16
#define HUB_SL_MAX_PAYLOAD 32
#define HUB_BLK_MAX_BYTES  (3 + HUB_BLK_MAX_FRAMES * (1 + HUB_SL_MAX_PAYLOAD) + 1)
#define HUB_LINE_MAX       (1 + 2 * HUB_BLK_MAX_BYTES + 2)

namespace hub {

// Bring the hub up: start the CC1101 and print the banner. Returns false if the
// radio was not found (the hub still answers P/V and says "radio down").
bool begin();

// Reprint the boot banner into the output ring. Called when the WebSocket
// (re)attaches so a freshly restarted server hears it without sending 'V'.
void reannounce();

// Feed bytes from the host (the server's line commands). Accumulates to a line.
void feed(const uint8_t *p, size_t n);

// One main-loop step: service the link (timeouts, retries) and the radio RX, and
// any pending host line / batch.
void loopStep();

// Copy up to `cap` bytes of pending hub output (log lines) into buf; returns the
// number of bytes copied and advances the read pointer. 0 when nothing pending.
size_t take(uint8_t *buf, size_t cap);

// True while a reliable send (S line or a batch) is in flight on the radio.
bool busy();

// RX debug (bring-up): flip per-packet RX logging on/off and print a counter
// line. Returns the new state. See the drop reasons in hub.cpp step().
bool rxDebugToggle();

}  // namespace hub

#endif
