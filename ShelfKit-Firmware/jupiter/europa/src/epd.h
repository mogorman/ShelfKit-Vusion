/**
 * @file epd.h
 * @brief Minimal driver for the SES-Imagotag e-paper display
 *
 * Display: Good Display GDEW026Z39 (2.6", native 296x152, black/white/red)
 * with the IL0373 controller, driven **rotated** as 152 wide x 296 tall -
 * exactly how the stock imagotag firmware drives the tag.
 * (GDEW0213Z16 2.13" panels: change EPD_W/EPD_H and the epd_open() TRES
 * bytes accordingly.)
 *
 * Wiring (this board, see documentation/signal-list.md):
 *   PA0 = D/C      (0 = command, 1 = data)
 *   PA1 = CS       (active low)
 *   PB2 = BUSY     (input; LOW = busy on these tags - see epd.c)
 *   PB5 = RST      (active low; NOTE: shared with the UART RX function -
 *                   UART0 must be off while the panel is driven)
 *   SPI: PC1 = SCK, PC2 = MOSI (see spi.h)
 *
 * Framebuffer format (BWR, one bit per pixel per plane):
 *   black/white plane: 0 = black ink, 1 = white
 *   red plane:         0 = red ink,   1 = white
 *   one byte holds 8 horizontal pixels, MSB = leftmost pixel:
 *   byte index = (y * EPD_W + x) / 8, bit = 0x80 >> (x & 7)
 *
 * Sizes: 5624 bytes per plane. Both planes together (11.2 KB) exceed the
 * 8 KB XRAM, so stream the frame in two steps with epd_upload() (see
 * epd_display()); a static image can live in CODE (const) memory instead.
 */

#ifndef EPD_DRIVER_H
#define EPD_DRIVER_H

#include <ax8052f143.h>
#include <libmftypes.h>

/* ── Panel selection ──────────────────────────────────────────────────── */
/* One file per panel in panels/, picked with SHELF_PANEL=<id> in the target's
 * sdcc-project.json. Such a file defines:
 *   EPD_W, EPD_H              size in pixels, portrait; EPD_W a multiple of 8
 *   EPD_OUT(b)                a transport byte (0 = ink) as this controller wants it
 *   panel_init()              everything between the reset and the first plane
 *   panel_before_refresh()    last steps before 0x12; returns BUSY's idle level
 * and may define EPD_HAS_PARTIAL: those two then also do a partial refresh (epd_partial).
 * The last two only under EPD_PANEL_CODE (epd.c). The server's side of a panel is its
 * preset in ShelfKit-Server/shelfkit/displays.py. */
#define SHELF_PANEL_GDEW026Z39  1       /* Vusion 2.6" BWR (Europa), the default */
#define SHELF_PANEL_E2213JS0    2       /* Vusion 2.2" BWR (Callisto) */

#ifndef SHELF_PANEL
#define SHELF_PANEL SHELF_PANEL_GDEW026Z39
#endif

#if SHELF_PANEL == SHELF_PANEL_GDEW026Z39
#include "panels/gdew026z39.h"
#elif SHELF_PANEL == SHELF_PANEL_E2213JS0
#include "panels/e2213js0.h"
#else
#error "SHELF_PANEL: no such panel, see epd.h"
#endif

/* Bytes per monochrome plane: round up (W*H/8). 32-bit math: W*H does
 * not fit SDCC's 16-bit int. */
#define EPD_PLANE_BYTES  ((uint16_t)(((uint32_t)EPD_W * EPD_H + 7u) / 8u))

/* ── API ──────────────────────────────────────────────────────────────── */
/* Set before epd_open(): 1 = a partial refresh, see SM_IMG_PARTIAL. Plane 0x10 then takes the
 * black/white picture on the glass and 0x13 the new one. Only with EPD_HAS_PARTIAL. */
extern uint8_t __xdata epd_partial;
/* Which partial waveform name (SM_IMG_PARTIAL_WAVE_* in shelfmsg.h) to use. */
extern uint8_t __xdata epd_partial_preset;
#ifdef SHELF_GREY_TEST
/* With epd_partial = 2: the waveform from the message, see SM_IMG_GREY. */
extern uint8_t __xdata epd_wave[14];
#endif

/* Everything needed to open the IL0373 panel (OTP LUT) for streaming. */
void epd_open(void);

/* Stream a plane in pieces: epd_stream_begin(0x10 or 0x13) selects the plane,
 * then any number of epd_stream_write() calls append bytes to it. */
extern uint16_t __xdata epd_crc;        /* CRC-CCITT of all bytes written; the caller resets it */
void epd_stream_begin(uint8_t cmd);
void epd_stream_write(const uint8_t __xdata *data, uint8_t len);

/* Put the panel into deep sleep (minimal power). */
void epd_sleep(void);

/* ── BUSY result codes (see epd_cmd_wait in epd.c) ────────────────────── */
/* Whatever a command that makes the panel busy reported. A refresh that does
 * not reach EPD_BUSY_DONE did not happen, no matter what the panel was sent:
 * EPD_BUSY_NONE in particular means the IL0373 never reacted at all (no supply,
 * no reset, wrong pin) - that is a wiring/power fault, not a timing one. */
#define EPD_BUSY_NONE       0   /* BUSY never left idle: nothing happened */
#define EPD_BUSY_DONE       1   /* BUSY pulsed and came back: command ran  */
#define EPD_BUSY_TIMEOUT    2   /* still busy when the wait ran out         */

/* Start a screen refresh (IL0373 0x12) without blocking: epd_refresh_begin()
 * notes the idle level of BUSY, epd_busy_active() says whether the waveform is
 * still running so the caller can sleep between polls. */
void epd_refresh_begin(void);
uint8_t epd_busy_active(void);

#endif /* EPD_DRIVER_H */
