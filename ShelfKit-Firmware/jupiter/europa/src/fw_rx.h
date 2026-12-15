/**
 * @file fw_rx.h
 * @brief Firmware OTA (ota_rx.c) and tag command/dump handler (cmd_rx.c)
 */

#ifndef FW_RX_H
#define FW_RX_H

#include <libmftypes.h>

/** Handle one DATA payload (OTA, flash/NFC dump, config, wipe). 1 = consumed. */
uint8_t fw_rx_data(const uint8_t __xdata *payload, uint8_t len) __reentrant;

/** 1 while an OTA transfer or multicast window is in progress. */
uint8_t fw_rx_active(void);

/* SPI flash / NFC read-back and multicast MISS reporting */
uint8_t fw_dump_active(void);
void    fw_dump_step(void) __reentrant;
uint8_t fw_dump_done(uint8_t result);
void    fw_mc_step(void) __reentrant;

/* OTA progress report: call fw_status_step() from the main loop while
 * fw_status_pending() is non-zero. Sends one FW_STATUS frame to the host. */
uint8_t fw_status_pending(void);
void fw_status_step(void);

/* main.c: radio on for a multicast window (1), or parked again after it (0) */
void tag_mc_radio(uint8_t on) __reentrant;

/* Internal hooks shared between ota_rx.c and cmd_rx.c */
uint8_t ota_rx_data(const uint8_t __xdata *payload, uint8_t len) __reentrant;
uint8_t ota_mc_report_pending(void);
uint8_t ota_mc_report_done(uint8_t result);
void    ota_cpu_reset(void);

#endif /* FW_RX_H */
