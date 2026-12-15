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

/* ── this device's own name (mDNS) ──────────────────────────────────────────
 * The ESP32 advertises itself as <ESP32_NAME>.local, so you can open its web
 * page at http://<name>.local/ without knowing its IP. Change it on the page
 * if you run more than one. */
const char* ESP32_NAME = "shelfhub";

/* ── the ShelfKit host / webui (first-boot default) ───────────────────────── */
/* The host listens on HOST_PORT; point SHELFKIT_HUB_TOKEN at HUB_TOKEN.
 * HOST_ADDR is where the ESP32 dials: the ShelfKit server's mDNS name
 * "shelfkit.local" (advertised on the server, e.g. via avahi) or a plain IP.
 * Keep it distinct from this device's own name (ESP32_NAME, "shelfhub"). The
 * field holds at most 15 characters. */
const char* HOST_ADDR = "shelfkit.local";
const int   HOST_PORT = 8766;
const char* HUB_TOKEN = "change-me-to-match-SHELFKIT_HUB_TOKEN";

/* ── hub radio backend (first-boot default) ──────────────────────────────────
 * "tag"    = the AX8052 hub board is the radio; this ESP relays its UART to the
 *            server (the always-on hub-over-IP bridge).
 * "cc1101" = this ESP runs the hub itself over a CC1101 module (hub_pins.h).
 * Change at runtime on the web page ("Radio") or with the serial `radio` command. */
#ifdef BOARD_T_EMBED
const char* HUB_RADIO = "cc1101";   // the T-Embed is the hub
#else
const char* HUB_RADIO = "tag";
#endif
