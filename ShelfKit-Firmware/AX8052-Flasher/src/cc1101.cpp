//
// cc1101.cpp - minimal CC1101 sub-GHz radio driver for the ShelfKit hub.
//
// See cc1101.h for the fixed PHY and why the hardware CRC is off.
//
// BRING-UP NOTE (needs the radio on the bench): the register addresses below are
// the standard CC1101 map, but the PHY values (MDMCFG/DEVIATN/XOSC/PA) are a
// datasheet starting point for 868.3 MHz / 25 kHz / 100 kbit / 15 dBm. The
// things to confirm against a live Vusion tag are the exact data-rate bits, the
// sync word, and the fixed-length + append-sync bits in PKT_CFG1. Nothing about
// the frame format (sl_frame.c) or this driver's architecture depends on them.
//
#include <Arduino.h>
#include <SPI.h>
#include <string.h>

#include "cc1101.h"
#include "hub_pins.h"

namespace {

// SPI bus commands (one byte, no data).
const uint8_t kSRES = 0x30;    // soft reset
const uint8_t kSIDLE = 0x34;   // go to idle
const uint8_t kSRX = 0x38;     // go to RX
const uint8_t kSTX = 0x39;     // go to TX (STXON = 0x3D)
const uint8_t kSTXON = 0x3D;
const uint8_t kSNOP = 0x18;    // no operation (read a status register)
const uint8_t kFLUSH = 0x5F;   // FLUSH_TX | FLUSH_RX

// Baseband register addresses (logical; addrByte() encodes them for the SPI).
const uint8_t kIOCFG0 = 0x02;
const uint8_t kFIFOTHR = 0x03;
const uint8_t kSYNC1 = 0x04;
const uint8_t kSYNC0 = 0x05;
const uint8_t kPKTLEN = 0x06;
const uint8_t kPKT_CFG1 = 0x07;
const uint8_t kPKT_CFG0 = 0x08;
const uint8_t kADDR = 0x09;
const uint8_t kFREQ2 = 0x0C, kFREQ1 = 0x0D, kFREQ0 = 0x0E;
const uint8_t kMDMCFG4 = 0x0F, kMDMCFG3 = 0x10, kMDMCFG2 = 0x11,
              kMDMCFG1 = 0x12, kMDMCFG0 = 0x13, kDEVIATN = 0x14, kFREQDEVM = 0x15;
const uint8_t kMCSM0 = 0x16, kMCSM1 = 0x17, kFOCCFG = 0x18, kBSCFG = 0x19;
const uint8_t kAGC2 = 0x1A, kAGC1 = 0x1B, kAGC0 = 0x1C;
const uint8_t kWOR = 0x1D, kFRECTRL1 = 0x1E, kFSTX3 = 0x1F, kFSTX2 = 0x20;
const uint8_t kRXBW = 0x21, kTXFIFO = 0x22, kRXTX = 0x23, kPCSRSS = 0x24,
              kPCSRS = 0x25, kADRSTX = 0x27;
const uint8_t kPARTNUM = 0x2C, kVERSION = 0x2D;
// Extended (0x40|reg) and test registers.
const uint8_t kXOSC = 0x3F, kFRECCOR = 0x40, kPA_TUNE = 0x41, kPAKCAL = 0x42,
              kOCP = 0x43;
const uint8_t kTEST3 = 0x6C, kTEST2 = 0x6D;   // test region, 0x40|reg form
// Status / data.
const uint8_t kST = 0x30, kPARTNUM_RD = 0x2C;
const uint8_t kFIFOSTAT = 0x17;   // status register (reads as 0x17)
const uint8_t kMARCSTATUS = 0x48; // status register (reads as 0x48)
const uint8_t kRSSI = 0x37;       // status register (reads as 0x37)
const uint8_t kFIFO = 0x3F;       // FIFO data port

// PKT_CFG1 bits. bit6 = fixed-length (ignore the length byte, use PKTLEN).
const uint8_t kCFG_FIXED = 0x40;
const uint8_t kCFG_APPEND_SYNC = 0x04;   // re-emit the sync word after each packet
const uint8_t kCFG_AUTOSEQ2 = 0x02;      // append a 2-byte auto sequence (kept 0 off)

// 868.300 MHz with a 26 MHz crystal: FREQ word = f_RF * 2^25 / F_xtal.
const uint32_t kFreqWord = (uint32_t)((double)868.3e6 * 33554432.0 / 26.0e6);

// Starting-point PHY (see the bring-up note). 2-FSK, 100 kbit/s, 25 kHz dev,
// 30/32 sync-word detection, 15 dBm.
const uint8_t kCfgMdm4 = 0x00;
const uint8_t kCfgMdm3 = 0x1D;   // 2-FSK, DCOFF on
const uint8_t kCfgMdm2 = 0x22;   // 30/32 sync word, preamble detection
 const uint8_t kCfgMdm1 = 0x0F;   // data rate: 100 kbit/s at 26 MHz (DR 0x0FC1), matches the tags
 const uint8_t kCfgMdm0 = 0xC1;
const uint8_t kCfgDev = 0x32;    // 25 kHz deviation (bring-up)
const uint8_t kCfgMscm0 = 0x18;
const uint8_t kCfgMscm1 = 0x07;
const uint8_t kCfgFoc = 0x16;
const uint8_t kCfgBsc = 0x6C;
const uint8_t kCfgAgc2 = 0x03, kCfgAgc1 = 0x0D, kCfgAgc0 = 0xC0;
const uint8_t kCfgFre = 0x56, kCfgFstx3 = 0x09, kCfgFstx2 = 0x7F;
const uint8_t kCfgRxbw = 0x2D;   // ~163.8 kHz RX bandwidth
const uint8_t kCfgXosc = 0x18;   // 26 MHz
const uint8_t kCfgFrec = 0x00;
const uint8_t kCfgPaTune = 0x89;  // max output (~15 dBm)
const uint8_t kCfgPakcal = 0x88;
const uint8_t kCfgOcp = 0xCF;
const uint8_t kCfgTest3 = 0x08;
const uint8_t kCfgTest2 = 0x35;
const uint8_t kCfgIocfg0 = 0x2C;  // GDO0 = DATA_READY (high when RX FIFO full)
const uint8_t kCfgFifothr = 0x20; // DATA_READY at 16 bytes (RX); TX at 16
const uint8_t kCfgPktCfg1 = kCFG_FIXED | kCFG_APPEND_SYNC;
const uint8_t kCfgPktCfg0 = 0x00; // HW CRC off, no status byte
const uint8_t kCfgPktLen = C1101_PKTLEN;

// 16-bit sync word CC AA, repeated to the 32-bit CC AA CC AA on air (SYNC1 = high
// byte, SYNC0 = low byte, 30/32 detection). Must match the AX5043 (config.c).
const uint8_t kCfgSync1 = 0xCC;
const uint8_t kCfgSync0 = 0xAA;

// 8-bit SPI address byte for a logical register.
uint8_t addrByte(uint8_t reg) { return (reg < 0x30) ? (uint8_t)(reg << 2) : (uint8_t)(0x40 | reg); }

void csLow()  { digitalWrite(kC1101Csn, LOW); }
void csHigh() { digitalWrite(kC1101Csn, HIGH); }

uint8_t spiTxRx(uint8_t b) {
  SPI.beginTransaction(SPISettings(C1101_SPI_HZ, MSBFIRST, SPI_MODE0));
  uint8_t r = SPI.transfer(b);
  SPI.endTransaction();
  return r;
}

void wr(uint8_t reg, uint8_t val) {
  csLow();
  spiTxRx(addrByte(reg));
  spiTxRx(val);
  csHigh();
}

uint8_t rd(uint8_t reg) {
  csLow();
  spiTxRx((uint8_t)(0x80 | addrByte(reg)));
  uint8_t v = spiTxRx(0x00);
  csHigh();
  return v;
}

void cmd(uint8_t c) {
  csLow();
  spiTxRx(c);
  csHigh();
}

void fifoWrite(const uint8_t* buf, uint8_t n) {
  csLow();
  spiTxRx(addrByte(kFIFO));
  for (uint8_t i = 0; i < n; i++) spiTxRx(buf[i]);
  csHigh();
}

void fifoRead(uint8_t* buf, uint8_t n) {
  csLow();
  spiTxRx((uint8_t)(0x80 | addrByte(kFIFO)));
  for (uint8_t i = 0; i < n; i++) buf[i] = spiTxRx(0x00);
  csHigh();
}

uint8_t rxCount() { return rd(kFIFOSTAT) & 0x3F; }

void toIdle() { cmd(kSIDLE); delayMicroseconds(20); }
void flushFifo() {
  csLow();
  spiTxRx(kFLUSH);
  spiTxRx(0x00);
  csHigh();
}

// Program the fixed PHY and leave the radio listening.
void configure() {
  wr(kXOSC, kCfgXosc);
  delay(5);
  wr(kFREQ2, (uint8_t)(kFreqWord >> 16));
  wr(kFREQ1, (uint8_t)(kFreqWord >> 8));
  wr(kFREQ0, (uint8_t)kFreqWord);
  wr(kMDMCFG4, kCfgMdm4);
  wr(kMDMCFG3, kCfgMdm3);
  wr(kMDMCFG2, kCfgMdm2);
  wr(kMDMCFG1, kCfgMdm1);
  wr(kMDMCFG0, kCfgMdm0);
  wr(kDEVIATN, kCfgDev);
  wr(kFREQDEVM, 0x00);
  wr(kMCSM0, kCfgMscm0);
  wr(kMCSM1, kCfgMscm1);
  wr(kFOCCFG, kCfgFoc);
  wr(kBSCFG, kCfgBsc);
  wr(kAGC2, kCfgAgc2);
  wr(kAGC1, kCfgAgc1);
  wr(kAGC0, kCfgAgc0);
  wr(kFSTX3, kCfgFstx3);
  wr(kFSTX2, kCfgFstx2);
  wr(kRXBW, kCfgRxbw);
  wr(kTXFIFO, 0x40);
  wr(kRXTX, 0x40);
  wr(kPCSRSS, 0x30);
  wr(kPCSRS, 0x30);
  wr(kADRSTX, 0x30);
  wr(kPA_TUNE, kCfgPaTune);
  wr(kPAKCAL, kCfgPakcal);
  wr(kOCP, kCfgOcp);
  wr(kFRECCOR, kCfgFrec);
  wr(kTEST3, kCfgTest3);
  wr(kTEST2, kCfgTest2);
  wr(kIOCFG0, kCfgIocfg0);
  wr(kSYNC1, kCfgSync1);
  wr(kSYNC0, kCfgSync0);
  wr(kPKTLEN, kCfgPktLen);
  wr(kPKT_CFG1, kCfgPktCfg1);
  wr(kPKT_CFG0, kCfgPktCfg0);
  wr(kADDR, 0x00);   // address matching done in software by the hub
  wr(kFIFOTHR, kCfgFifothr);
  flushFifo();
  cmd(kSRX);
}

}  // namespace

namespace cc1101 {

bool begin() {
#ifdef BOARD_T_EMBED
  // The T-Embed gates the CC1101 supply through kC1101Power and selects the
  // band with two GPIOs: power on, then 868.3 MHz = SW1 low + SW0 high. The
  // rail needs a moment to settle before the chip answers on SPI.
  pinMode(kC1101Power, OUTPUT); digitalWrite(kC1101Power, HIGH);
  pinMode(kC1101Sw1, OUTPUT); digitalWrite(kC1101Sw1, LOW);
  pinMode(kC1101Sw0, OUTPUT); digitalWrite(kC1101Sw0, HIGH);
  delay(150);
#endif
  pinMode(kC1101Mosi, OUTPUT);
  pinMode(kC1101Csn, OUTPUT);
  digitalWrite(kC1101Csn, HIGH);
  SPI.begin(kC1101Sck, kC1101Miso, kC1101Mosi, -1);   // CS managed by hand

  // Soft reset, then verify the part answers (PARTNUM 0x42 = CC1101).
  cmd(kSRES);
  delay(50);
  if (partNumber() == 0) return false;
  configure();
  return true;
}

uint8_t partNumber() { return rd(kPARTNUM_RD); }

bool rxReady() { return rxCount() >= C1101_PKTLEN; }

int readPacket(uint8_t* buf) {
  if (rxCount() < C1101_PKTLEN) {
    flushFifo();
    return 0;
  }
  fifoRead(buf, C1101_PKTLEN);
  flushFifo();
  cmd(kSRX);
  return C1101_PKTLEN;
}

bool sendFrame(const uint8_t* frame, uint8_t len) {
  static uint8_t pkt[C1101_PKTLEN];
  if (len > C1101_PKTLEN) return false;
  memset(pkt, 0, sizeof pkt);
  memcpy(pkt, frame, len);
  toIdle();
  flushFifo();
  fifoWrite(pkt, C1101_PKTLEN);
  cmd(kSTXON);
  // Wait for TX_DONE (MARCSTATUS bit 4), up to ~5 ms.
  for (int i = 0; i < 200; i++) {
    if (rd(kMARCSTATUS) & 0x10) {
      toIdle();
      cmd(kSRX);
      return true;
    }
    delayMicroseconds(25);
  }
  toIdle();
  cmd(kSRX);
  return false;
}

int8_t lastRssi() {
  // The CC1101's raw RSSI register; the dBm scaling factor is part-number and
  // bandwidth dependent, so this is reported as-is and calibrated at bring-up.
  return (int8_t)rd(kRSSI);
}

}  // namespace cc1101
