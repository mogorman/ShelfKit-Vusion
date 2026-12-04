#pragma once
/* AX8052-Flasher hub-over-IP configuration.
 *
 * The values below are FIRST-BOOT DEFAULTS only: they seed the device's stored
 * config once. After that, edit everything at runtime on the built-in web page
 * (http://<esp-ip>/, or the "ShelfKit-hub-<port>" config AP when Wi-Fi isn't up
 * yet): the Wi-Fi SSID + password, and the ShelfKit host (WS host + port) +
 * token. The hub wiring comes from ax_pins.h (kPinUartTxd/Rxd, kPinBoot,
 * kPinResetN); re-flash only to change those. */

/* ── Wi-Fi (first-boot default) ───────────────────────────────────────────── */
const char* WIFI_SSID = "YOUR-SSID";
const char* WIFI_PASS = "YOUR-PASSWORD";

/* ── the ShelfKit host / webui (first-boot default) ───────────────────────── */
/* The host listens on HOST_PORT; point SHELFKIT_HUB_TOKEN at HUB_TOKEN.       */
const char* HOST_ADDR = "192.168.1.100";
const int   HOST_PORT = 8766;
const char* HUB_TOKEN = "change-me-to-match-SHELFKIT_HUB_TOKEN";
