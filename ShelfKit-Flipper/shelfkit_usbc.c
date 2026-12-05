#include "shelfkit_usbc.h"

#include <furi_hal_usb_cdc.h>

// We only act on the connect state; rx/tx are polled from the app's timer, and
// the control-line / line-coding events are irrelevant to a raw byte bridge.
static void usbc_state(void* ctx, CdcState state) {
    ShelfKitUsbc* u = ctx;
    u->connected = (state == CdcStateConnected);
}
static void usbc_noop(void* ctx) {
    (void)ctx;
}
static void usbc_ctrl(void* ctx, CdcCtrlLine lines) {
    (void)ctx;
    (void)lines;
}
static void usbc_cfg(void* ctx, struct usb_cdc_line_coding* cfg) {
    (void)ctx;
    (void)cfg;
}

void shelfkit_usbc_init(ShelfKitUsbc* u, uint8_t if_num) {
    u->if_num = if_num;
    u->connected = false;
    CdcCallbacks cb = {
        .tx_ep_callback = usbc_noop,
        .rx_ep_callback = usbc_noop,
        .state_callback = usbc_state,
        .ctrl_line_callback = usbc_ctrl,
        .config_callback = usbc_cfg,
    };
    furi_hal_cdc_set_callbacks(if_num, &cb, u);
}

void shelfkit_usbc_deinit(ShelfKitUsbc* u) {
    u->connected = false;
}

bool shelfkit_usbc_connected(const ShelfKitUsbc* u) {
    return u->connected;
}

size_t shelfkit_usbc_send(ShelfKitUsbc* u, const uint8_t* data, size_t len) {
    size_t off = 0;
    while(off < len) {
        if(!u->connected)
            return off; // host gone: stop rather than spin
        size_t n = len - off;
        if(n > CDC_DATA_SZ)
            n = CDC_DATA_SZ;
        furi_hal_cdc_send(u->if_num, (uint8_t*)data + off, (uint16_t)n);
        off += n;
    }
    return off;
}

size_t shelfkit_usbc_receive(ShelfKitUsbc* u, uint8_t* out, size_t max) {
    int32_t n = furi_hal_cdc_receive(u->if_num, out, (uint16_t)max);
    return n > 0 ? (size_t)n : 0;
}
