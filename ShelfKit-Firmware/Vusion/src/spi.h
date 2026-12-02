/**
 * @file spi.h
 * @brief Minimal hardware SPI master driver for the AX8052 (AX8052F143)
 *
 * Uses the AX8052's built-in SPI master/slave controller in master mode,
 * SPI mode 0 (CPOL=0, CPHA=0), MSB first - what the IL0373 e-paper
 * controller requires (the clock mode is set by SPCLKSRC bits 7:6).
 *
 * Pin assignments (see board.h and documentation/signal-list.md):
 *   PC1 = SCK, PC2 = MOSI, PC3 = MISO
 *   chip selects: PA1 = EPD, PB1 = NFC, PC0 = FLASH (all active low)
 *
 * Register semantics (SPCLKSRC per AND9349 Table, SPMODE per vendor SDK usage):
 *   SPCLKSRC  bits 7:6 = SPSCKPH/SPSCKINV (CPHA/CPOL), bits 5:3 = prescaler,
 *             bits 2:0 = source (000 FRCOSC 20 MHz ... 110 SysClock, 111 off).
 *   SPMODE    0x01 = master, MSB first. Bit 3 = hardware busy flag.
 *   SPSHREG   write = start one 8-bit transfer, read = last received byte
 *   SPSTATUS  bit 0 = transfer complete (RX data valid), cleared by reading
 *             SPSHREG. bit 2 = TX done.
 */

#ifndef SPI_H
#define SPI_H

#include <ax8052f143.h>
#include <libmftypes.h>

/* SPI clock byte (see the header comment for the bit layout):
 *   bits 7:6 = SPSCKPH/SPSCKINV (CPHA/CPOL), bits 5:3 = prescaler, bits 2:0 = source.
 * 0x18 = FRCOSC/8 = 2.5 MHz with CPHA=CPOL=0, i.e. SPI mode 0 - what the IL0373
 * e-paper panel needs. 0xD8 (the LibMF TFT-LCD clock) sets bits 7:6, i.e. mode 3,
 * which the panel does not react to (BUSY never pulses) even though the passive
 * SPI flash still reads fine. */
#define SPI_CLKSRC_BYTE  0x18

/* Devices on the shared SPI bus */
typedef enum {
    SPI_DEV_FLASH = 0,  /* CS on PC0 */
    SPI_DEV_NFC,        /* CS on PB1 */
    SPI_DEV_EPD         /* CS on PA1 */
} spi_dev_t;

/* Enable the SPI unit as master (mode 0, MSB first) and configure the
 * SCK/MOSI/MISO pins and all chip selects. Idempotent; all CS idle high. */
void spi_init(void);

/* Pull a device's chip select low / high (active low CS). */
void spi_select(spi_dev_t dev);
void spi_deselect(spi_dev_t dev);

/* Full-duplex transfer of one byte; returns the byte shifted in. */
uint8_t spi_transfer(uint8_t byte);

/* Write len bytes (received data is discarded). */
void spi_write(const uint8_t *buf, uint16_t len);

/* Read len bytes, sending 0x00 on MOSI. */
void spi_read(uint8_t *buf, uint16_t len);

#endif /* SPI_H */
