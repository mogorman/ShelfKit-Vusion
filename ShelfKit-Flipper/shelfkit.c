#include <furi.h>
#include <furi_hal.h>
#include <core/common_defines.h>

#include <gui/gui.h>
#include <gui/view.h>
#include <gui/view_dispatcher.h>
#include <gui/canvas.h>
#include <gui/elements.h>

#include <stdlib.h>
#include <string.h>

#include "shelfkit_config.h"
#include "shelfkit_subghz.h"
#include "shelfkit_usbc.h"

#define SHELFKIT_LINE_MAX 64

// A hub that talks to the tags on the Flipper's own CC1101 sub-GHz radio and to
// the server on its USB serial port, speaking the same hub command protocol as
// the AX8052 hub (ShelfKit-Server/shelfkit/hubhost.py): P -> PONG, S/B -> one or
// more reliable DATA frames -> "SENT <addr> ok att=N", D -> "OK img". The server
// is the master; the Flipper just drives the air. Tag polls (RX) are not handled
// yet - this is the transmit side, which a blink on a real tag confirms.
typedef struct {
    bool usbc; // host serial attached
    bool radio; // CC1101 up
    uint32_t tx; // frames transmitted
    char last[SHELFKIT_LINE_MAX]; // most recent command, for the meter
} ShelfKitModel;

typedef struct {
    Gui* gui;
    ViewDispatcher* dispatcher;
    View* view;
    FuriTimer* poller;
    bool running;
    ShelfKitUsbc usbc; // USB CDC -> the server
    uint8_t seq; // shelflink sequence counter for TX frames
    char line[SHELFKIT_LINE_MAX];
    size_t line_pos;
} ShelfKitApp;

static void shelfkit_draw(Canvas* canvas, void* model) {
    ShelfKitModel* m = model;
    canvas_clear(canvas);
    canvas_set_font(canvas, FontPrimary);
    canvas_draw_str(canvas, 0, 10, "ShelfKit CC1101 hub");

    char buf[40];
    snprintf(buf, sizeof(buf), "usb %s  cc1101 %s", m->usbc ? "on" : "off", m->radio ? "up" : "down");
    canvas_set_font(canvas, FontSecondary);
    canvas_draw_str(canvas, 0, 22, buf);
    snprintf(buf, sizeof(buf), "tx %lu", (unsigned long)m->tx);
    canvas_draw_str(canvas, 0, 34, buf);
    canvas_draw_str(canvas, 0, 46, m->last);
}

static void sk_usbc_send(ShelfKitApp* app, const char* s) {
    shelfkit_usbc_send(&app->usbc, (const uint8_t*)s, strlen(s));
}

// Decode a hex string into bytes. Returns the byte count, 0 if odd-length or
// non-hex.
static size_t hex_to_bytes(const char* s, uint8_t* out, size_t outcap) {
    size_t n = strlen(s);
    if(n & 1)
        return 0;
    size_t half = n / 2;
    if(half > outcap)
        return 0;
    for(size_t i = 0; i < half; i++) {
        char hi = s[2 * i], lo = s[2 * i + 1];
        int v;
        if(hi >= '0' && hi <= '9')
            v = hi - '0';
        else if(hi >= 'a' && hi <= 'f')
            v = hi - 'a' + 10;
        else if(hi >= 'A' && hi <= 'F')
            v = hi - 'A' + 10;
        else
            return 0;
        int w;
        if(lo >= '0' && lo <= '9')
            w = lo - '0';
        else if(lo >= 'a' && lo <= 'f')
            w = lo - 'a' + 10;
        else if(lo >= 'A' && lo <= 'F')
            w = lo - 'A' + 10;
        else
            return 0;
        out[i] = (uint8_t)((v << 4) | w);
    }
    return half;
}

// One DATA frame, sent once (no RX to confirm the tag's ACK, so att=1 and the
// result is optimistic - the server's own retry window and the tag's next poll
// catch a miss).
static void sk_send_data(ShelfKitApp* app, uint16_t addr, const uint8_t* payload, size_t len) {
    skz_tx(SRRF_T_DATA, 0, addr, app->seq++, payload, len);
    ShelfKitModel* m = view_get_model(app->view);
    m->tx++;
}

static void handle_s(ShelfKitApp* app, const char* hex) {
    uint8_t b[160];
    size_t n = hex_to_bytes(hex, b, sizeof(b));
    // [addr_lo addr_hi payload... chk]  -> sum over all bytes == 0
    if(n < 3) {
        sk_usbc_send(app, "ERR len\n");
        return;
    }
    uint8_t sum = 0;
    for(size_t i = 0; i < n; i++)
        sum += b[i];
    if(sum != 0) {
        sk_usbc_send(app, "ERR chk\n");
        return;
    }
    uint16_t addr = (uint16_t)b[0] | ((uint16_t)b[1] << 8);
    sk_send_data(app, addr, b + 2, (size_t)(n - 3));
    char r[24];
    snprintf(r, sizeof(r), "SENT %04x ok att=1\n", addr);
    sk_usbc_send(app, r);
}

static void handle_b(ShelfKitApp* app, const char* hex) {
    uint8_t b[400];
    size_t n = hex_to_bytes(hex, b, sizeof(b));
    if(n < 4) {
        sk_usbc_send(app, "ERR len\n");
        return;
    }
    uint8_t sum = 0;
    for(size_t i = 0; i < n; i++)
        sum += b[i];
    if(sum != 0) {
        sk_usbc_send(app, "ERR chk\n");
        return;
    }
    uint16_t addr = (uint16_t)b[0] | ((uint16_t)b[1] << 8);
    uint8_t count = b[2];
    size_t p = 3;
    for(int f = 0; f < count; f++) {
        if(p + 1 >= n)
            break; // the final byte is the checksum
        uint8_t flen = b[p++];
        if(p + flen > n - 1)
            break;
        sk_send_data(app, addr, b + p, flen);
        p += flen;
    }
    char r[24];
    snprintf(r, sizeof(r), "SENT %04x ok att=1\n", addr);
    sk_usbc_send(app, r);
}

static void handle_line(ShelfKitApp* app, const char* line, size_t len) {
    ShelfKitModel* m = view_get_model(app->view);
    snprintf(m->last, sizeof(m->last), "%.*s", len < 32 ? (int)len : 32, line);

    if(len == 1 && line[0] == 'P') {
        sk_usbc_send(app, "PONG\n");
    } else if(line[0] == 'D') {
        sk_usbc_send(app, "OK img\n"); // the Flipper has no panel; acknowledge
    } else if(line[0] == 'S' && len > 1) {
        handle_s(app, line + 1);
    } else if(line[0] == 'B' && len > 1) {
        handle_b(app, line + 1);
    } else {
        sk_usbc_send(app, "ERR cmd\n");
    }
}

// Fired by the poller (thread context, safe to commit the model).
static void shelfkit_poll(void* context) {
    ShelfKitApp* app = context;
    if(!app->running)
        return;

    ShelfKitModel* m = view_get_model(app->view);
    m->usbc = shelfkit_usbc_connected(&app->usbc);
    m->radio = skz_up();

    if(shelfkit_usbc_connected(&app->usbc)) {
        uint8_t buf[64];
        size_t n;
        while((n = shelfkit_usbc_receive(&app->usbc, buf, sizeof(buf))) > 0) {
            for(size_t i = 0; i < n; i++) {
                char c = (char)buf[i];
                if(c == '\n') {
                    if(app->line_pos) {
                        app->line[app->line_pos] = 0;
                        handle_line(app, app->line, app->line_pos);
                        app->line_pos = 0;
                    }
                } else if(c != '\r') {
                    if(app->line_pos < SHELFKIT_LINE_MAX - 1)
                        app->line[app->line_pos++] = c;
                }
            }
        }
    }

    view_commit_model(app->view, true);
}

static uint32_t shelfkit_back(void* context) {
    ShelfKitApp* app = context;
    view_dispatcher_stop(app->dispatcher);
    return 1;
}

int32_t shelfkit(void* p) {
    UNUSED(p);
    ShelfKitApp* app = malloc(sizeof(ShelfKitApp));
    memset(app, 0, sizeof(*app));

    app->gui = furi_record_open(RECORD_GUI);
    app->dispatcher = view_dispatcher_alloc();
    view_dispatcher_set_event_callback_context(app->dispatcher, app);

    app->view = view_alloc();
    view_allocate_model(app->view, ViewModelTypeLocking, sizeof(ShelfKitModel));
    view_set_draw_callback(app->view, shelfkit_draw);
    view_set_previous_callback(app->view, shelfkit_back);
    view_set_context(app->view, app);
    view_dispatcher_add_view(app->dispatcher, 255, app->view);
    view_dispatcher_attach_to_gui(app->dispatcher, app->gui, ViewDispatcherTypeFullscreen);

    shelfkit_usbc_init(&app->usbc, SHELFKIT_CDC_IF);
    skz_init(); // bring up the CC1101 in the shelflink profile

    app->poller = furi_timer_alloc(shelfkit_poll, FuriTimerTypePeriodic, app);
    app->running = true;
    furi_timer_start(app->poller, 20);

    view_dispatcher_run(app->dispatcher);

    app->running = false;
    furi_timer_stop(app->poller);
    furi_timer_free(app->poller);
    skz_deinit();
    shelfkit_usbc_deinit(&app->usbc);

    view_dispatcher_free(app->dispatcher);
    view_free(app->view);
    free(app);
    return 0;
}
