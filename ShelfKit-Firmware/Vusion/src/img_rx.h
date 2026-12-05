/**
 * @file img_rx.h
 * @brief Receives an image from the hub (SM_OP_IMG_* in shelfmsg.h) straight into the e-paper
 */

#ifndef IMG_RX_H
#define IMG_RX_H

#include <libmftypes.h>

/* Feeds one DATA payload from the hub. Returns 1 if it was an image message. */
uint8_t img_rx_data(const uint8_t __xdata *payload, uint8_t len);

/* 1 while a transfer is running (and the last piece arrived less than ~10 s ago).
 * The tag keeps its own polls quiet meanwhile so they do not collide with the hub. */
uint8_t img_rx_active(void);

/* 1 while the panel's refresh waveform is running (the radio is parked and the MCU
 * may sleep: main() polls with shelfhw_poll() instead of shelfhw_poll_awake()). */
uint8_t img_rx_refreshing(void);

/* Wake-up-timer ticks spent in refresh waveforms since boot (the panel supply is the
 * load then, not the MCU or the radio): an input of the power estimate in main.c. */
uint32_t img_rx_panel_ticks(void);

/* Called once per poll: a panel that was left powered (a refresh that never reported
 * done, a transfer that was abandoned) is put to sleep and its rail cut. */
void img_rx_idle(void);

/* The outcome of the last completed refresh, carried to the hub over the radio in the
 * next poll (the tag's UART is off during panel ops). img_rx_result_pending() is 1
 * until one poll has been ACKed carrying it; main.c reads img_res_busy straight into
 * the poll and calls img_rx_result_done() on the ACK. */
uint8_t img_rx_result_pending(void);
void img_rx_result_done(void);
extern uint8_t __xdata img_res_busy;   /* status low 2 bits | bit 3 = fast B/W path */

/* CRC-16 of the last cleanly-refreshed image, or 0 if none yet. main.c copies it into
 * every poll (SM_POLL_IMGCHK_*) so the server can tell which tags drifted. */
uint16_t img_rx_chk(void);

/* Implemented in main.c: park the radio (deep sleep) and cancel the listen window. */
void tag_radio_park(void);

/* Implemented in main.c: arm a check-in `seconds` from now. img_rx.c calls this right
 * after a refresh so the new image checksum reaches the hub promptly. */
void tag_poll_soon(uint32_t seconds);

#endif /* IMG_RX_H */
