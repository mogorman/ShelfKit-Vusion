#ifndef NET_RELAY_H
#define NET_RELAY_H

#include <stdbool.h>

// Hub-over-IP bridge: the hub's UART1 carried to the ShelfKit host over a
// WebSocket, with a built-in web page + config AP. Always running alongside the
// flasher console. Bring it up once from setup(), service it every loop().
void net_init(void);   // load config, bring up WiFi/AP + web page + WS client + hub UART1
void net_loop(void);   // service web client, wifi/ws reconnect, pump hub UART1 -> WS

// Handle a relay console command (net/config/wifi/ap/reboot/device/boot/factory).
// Returns true when the command is recognized (main.cpp should not fall through).
bool net_handle(const char* cmd, const char* arg1);

#endif
