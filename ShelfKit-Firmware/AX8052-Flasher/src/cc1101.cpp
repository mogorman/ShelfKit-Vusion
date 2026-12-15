//
// cc1101.cpp - CC1101 sub-GHz radio driver for the ShelfKit hub.
//
// RadioLib does the SPI framing, register/status access and command strobes
// (it is the library the LilyGO T-Embed CC1101 examples use). We keep the
// ShelfKit PHY and do the AX5043-compatible framing ourselves:
//
//   RX: 30/32 sync CC AA CC AA, fixed 64-byte capture slot after sync,
//       hardware CRC and whitening off, parse the leading (len + 2) bytes.
//   TX: no CC1101 preamble/sync; we prepend the AX5043 0x7E preamble and the
//       32-bit sync ourselves, then the already-packed frame (CRC included).
//
#include <Arduino.h>
#include <SPI.h>
#include <Wire.h>
#include <RadioLib.h>
#include <string.h>
#include <stdio.h>
#include <math.h>

#include "cc1101.h"
#include "hub_pins.h"

namespace {

// The AX5043 preamble is 112 bits (14 bytes) of 0x7E, sent MSB first, then the
// 32-bit sync CC AA CC AA. A CC1101 can only auto-send an alternating 0xAA
// preamble, so TX builds these bytes explicitly with the CC1101's own
// preamble/sync transmission disabled (SYNC_MODE = 0).
const uint8_t kPreambleByte = 0x7E;   // the tag's AX5043 RX match
const uint8_t kPreambleLen = 14;
const uint8_t kSync[4] = {0xCC, 0xAA, 0xCC, 0xAA};

// The T-Embed wires the CC1101 (and LCD/SD/nRF24) to the HSPI pins; the vendor
// factory/example code drives it on a dedicated HSPI instance.
SPIClass radioSpi(HSPI);
Module mod(kC1101Csn, kC1101Gdo0, RADIOLIB_NC, kC1101Gdo2, radioSpi);
CC1101 radio(&mod);

bool radio_up = false;
int16_t last_error = RADIOLIB_ERR_NONE;
bool g_xl9555 = false;
uint8_t g_sync_mode = 0x03;
uint8_t g_mod_format = 0x00;   // MDMCFG2 MOD_FORMAT: 0=2FSK, 1=GFSK, 7=MSK
bool    g_dcfilt_off = false;
uint8_t g_bscfg = 0x6C;        // captured from the radio at begin()
uint8_t g_foccfg = 0x1D;

// T-Embed CC1101 Plus uses a PCA9555/XL9555 I2C expander for the RF switch:
// P00=SW1, P01=SW0, P03=shared 3V3 rail. On the non-Plus these are GPIO47/48.
// Probe 0x22; if present, configure P00/P01/P03 as outputs and select 868.
bool xl9555_init() {
  Wire.begin(8, 18);
  Wire.beginTransmission(0x22);
  if (Wire.endTransmission() != 0) return false;
  // config port0: P00,P01,P03 outputs (0), others inputs (1) -> 0xF4
  Wire.beginTransmission(0x22); Wire.write(0x06); Wire.write(0xF4); Wire.endTransmission();
  // output port0: SW1=0 (P00), SW0=1 (P01), rail on (P03) -> 0x0A
  Wire.beginTransmission(0x22); Wire.write(0x02); Wire.write(0x0A); Wire.endTransmission();
  return true;
}
int8_t last_rssi = -128;

// GDO2 = carrier sense: a hardware presence latch, independent of demod/sync and
// of main-loop timing. Counts rising edges so a brief tag burst is never missed.
volatile uint32_t g_cs_events = 0;
void csIsr() { g_cs_events++; }

void setRxConfig() {
  // Fixed packet length = full capture slot, no CRC, no whitening, normal FIFO.
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_PKTCTRL0, 0x00);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_PKTLEN, C1101_PKTLEN);
  // No PQT (the 0x7E preamble has long runs), no appended status, no address
  // filtering (the hub filters in software).
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_PKTCTRL1, 0x00);
  // 2-FSK, 30/32 repeated sync (SYNC_MODE = 3).
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_MDMCFG2, (uint8_t)((g_dcfilt_off?0x80:0) | (g_mod_format << 4) | g_sync_mode));
  // GDO2 = carrier sense (0x0E): presence latch for the RXdbg watch.
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_IOCFG2, 0x0E);
  // After a packet, go idle so the FIFO stops filling while we read it.
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_MCSM1, 0x00);
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_FLUSH_RX);
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_RX);
}

uint8_t readStatus(uint8_t reg) {
  // CC1101 status registers can glitch while the radio updates them; read twice
  // and keep the stable value (datasheet errata / RadioLib does the same for
  // available-bytes checks).
  uint8_t a = radio.SPIreadRegister(reg);
  uint8_t b = radio.SPIreadRegister(reg);
  return (a == b) ? b : radio.SPIreadRegister(reg);
}

}  // namespace

namespace cc1101 {

int8_t readRssiDbm();   // defined below (live RSSI register read)

// Raw bit-banged SPI (mode 0) on the CC1101 pins. Used only by bitbangProbe()
// before RadioLib claims the bus, so this is a pure electrical check.
static uint8_t bbXfer(uint8_t out) {
  uint8_t in = 0;
  for (int i = 7; i >= 0; i--) {
    digitalWrite(kC1101Mosi, (out >> i) & 1);
    delayMicroseconds(2);
    digitalWrite(kC1101Sck, 1);
    delayMicroseconds(2);
    in = (uint8_t)((in << 1) | (digitalRead(kC1101Miso) ? 1 : 0));
    digitalWrite(kC1101Sck, 0);
    delayMicroseconds(2);
  }
  return in;
}
static uint8_t bbRead(uint8_t addr) {
  digitalWrite(kC1101Csn, LOW);
  delayMicroseconds(2);
  bbXfer((uint8_t)(addr | 0x80));
  uint8_t v = bbXfer(0x00);
  digitalWrite(kC1101Csn, HIGH);
  delayMicroseconds(2);
  return v;
}
void bitbangProbe(uint8_t* part, uint8_t* ver) {
  pinMode(kC1101Sck, OUTPUT);  digitalWrite(kC1101Sck, 0);
  pinMode(kC1101Mosi, OUTPUT); digitalWrite(kC1101Mosi, 0);
  pinMode(kC1101Csn, OUTPUT);  digitalWrite(kC1101Csn, HIGH);
  pinMode(kC1101Miso, INPUT);
  delayMicroseconds(20);
  *part = bbRead(0x30);
  *ver = bbRead(0x31);
}

void lineProbe(int* pu, int* pd) {
  pinMode(kC1101Csn, OUTPUT); digitalWrite(kC1101Csn, HIGH);
  pinMode(kC1101Miso, INPUT_PULLUP);
  delayMicroseconds(50);
  *pu = digitalRead(kC1101Miso);
  pinMode(kC1101Miso, INPUT_PULLDOWN);
  delayMicroseconds(50);
  *pd = digitalRead(kC1101Miso);
  pinMode(kC1101Miso, INPUT);
}

bool begin() {
#ifdef BOARD_T_EMBED
  // The T-Embed gates the CC1101 supply through kC1101Power and selects the
  // band with two GPIOs: power on, then 868.3 MHz = SW1 low + SW0 high. The
  // rail needs a moment to settle before the chip answers on SPI.
  pinMode(kC1101Power, OUTPUT); digitalWrite(kC1101Power, HIGH);
  pinMode(kC1101Sw1, OUTPUT); digitalWrite(kC1101Sw1, LOW);
  pinMode(kC1101Sw0, OUTPUT); digitalWrite(kC1101Sw0, HIGH);
  // Deselect the other devices on the shared SPI bus (LCD, SD) before we talk
  // to the CC1101, or they drive MISO.
  pinMode(kDisplayCs, OUTPUT); digitalWrite(kDisplayCs, HIGH);
  pinMode(kSdCardCs, OUTPUT); digitalWrite(kSdCardCs, HIGH);
  pinMode(kNRF24Cs, OUTPUT); digitalWrite(kNRF24Cs, HIGH);   // nRF24 deselected
  pinMode(kNRF24Ce, OUTPUT); digitalWrite(kNRF24Ce, LOW);    // nRF24 standby
  pinMode(kC1101Csn, OUTPUT); digitalWrite(kC1101Csn, HIGH);
  g_xl9555 = xl9555_init();   // Plus variant: RF switch + rail on the expander
  delay(150);
#endif
  // Start the HSPI bus on the CC1101 pins first; RadioLib's later begin() on
  // the same instance is a no-op.
  radioSpi.begin(kC1101Sck, kC1101Miso, kC1101Mosi);
  delay(20);

  last_error = RADIOLIB_ERR_NONE;
  int16_t state = radio.begin(868.3f, 100.0f, 25.0f, 203.0f, 10, 16);
  if (state == RADIOLIB_ERR_NONE) {
    g_bscfg = radio.SPIreadRegister(RADIOLIB_CC1101_REG_BSCFG);
    g_foccfg = radio.SPIreadRegister(RADIOLIB_CC1101_REG_FOCCFG);
  }
  if (state != RADIOLIB_ERR_NONE) {
    last_error = state;
    radio_up = false;
    return false;
  }

  // The tag sends a 32-bit CC AA CC AA sync, but the CC1101 30/32 detector does
  // not lock on it; the 16/16 detector locks on the first CC AA and the second
  // CC AA lands in the FIFO as data. Use 16/16 and strip that leading CC AA
  // (pollFrame) so the buffer starts at the length byte.
  radio.setCrcFiltering(false);        // AX5043 uses a different CRC-16
  pinMode(kC1101Gdo2, INPUT);
  attachInterrupt(digitalPinToInterrupt(kC1101Gdo2), csIsr, RISING);
  radio_up = true;
  setSync(0xCC, 0xAA, 2);              // no preamble, 16/16 (0x7E has edges but too few for PQT)
  setRxConfig();
  return true;
}

uint8_t partNumber() { return radio.SPIreadRegister(RADIOLIB_CC1101_REG_PARTNUM); }
uint8_t version() { return radio.SPIreadRegister(RADIOLIB_CC1101_REG_VERSION); }
int16_t lastError() { return last_error; }
uint32_t carrierEvents() { return g_cs_events; }

int pollFrame(uint8_t* buf, int cap) {
  if (!radio_up) return 0;

  static uint8_t prev_have = 0;
  static uint32_t prev_ms = 0;

  uint8_t st = readStatus(RADIOLIB_CC1101_REG_RXBYTES);
  if (st & 0x80) {                     // RXFIFO overflow: drop and restart
    prev_have = 0;
    setRxConfig();
    return 0;
  }
  uint8_t have = st & 0x7F;
  if (have == 0) { prev_have = 0; return 0; }
  if (have != prev_have) { prev_have = have; prev_ms = millis(); return 0; }

  // Complete when the slot is full (noise fills the rest) or when the FIFO has
  // stopped growing (the demod stopped at the real, shorter AX5043 frame).
  bool full = (have >= C1101_PKTLEN);
  bool stable = ((uint32_t)(millis() - prev_ms) >= 8);
  if (!full && !stable) return 0;

  uint8_t take = (have > C1101_PKTLEN) ? C1101_PKTLEN : have;
  uint8_t tmp[C1101_PKTLEN];
  radio.SPIreadRegisterBurst(RADIOLIB_CC1101_REG_FIFO, take, tmp);
  last_rssi = readRssiDbm();
  setRxConfig();                       // flush leftovers and re-arm RX
  prev_have = 0;

  // With 16/16 sync the detector locks on the first CC AA of the tag's 32-bit
  // CC AA CC AA; the second CC AA is the first two FIFO bytes. Drop it.
  uint8_t off = 0;
  if (take >= 2 && tmp[0] == 0xCC && tmp[1] == 0xAA) off = 2;
  uint8_t avail = (uint8_t)(take - off);
  int n = (cap < avail) ? cap : avail;
  memcpy(buf, tmp + off, (size_t)n);
  return n;
}

bool sendFrame(const uint8_t* frame, uint8_t len) {
  if (!radio_up) return false;

  uint8_t buf[C1101_PKTLEN];
  uint8_t n = 0;
  for (uint8_t i = 0; i < kPreambleLen && n < sizeof buf; i++) buf[n++] = kPreambleByte;
  for (uint8_t i = 0; i < sizeof kSync && n < sizeof buf; i++) buf[n++] = kSync[i];
  if ((size_t)len > sizeof buf - n) return false;
  memcpy(&buf[n], frame, len);
  n = (uint8_t)(n + len);

  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_IDLE);
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_FLUSH_TX);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_PKTCTRL0, 0x00);  // fixed, no CRC
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_PKTLEN, n);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_PKTCTRL1, 0x00);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_MDMCFG2, 0x00);   // no preamble/sync
  radio.SPIwriteRegisterBurst(RADIOLIB_CC1101_REG_FIFO, buf, n);
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_TX);

  bool ok = false;
  uint32_t t0 = millis();
  while ((uint32_t)(millis() - t0) < 50) {
    uint8_t m = readStatus(RADIOLIB_CC1101_REG_MARCSTATE) & 0x1F;
    if (m == RADIOLIB_CC1101_MARC_STATE_IDLE || m == RADIOLIB_CC1101_MARC_STATE_TX_END) {
      ok = true;
      break;
    }
    delayMicroseconds(50);
  }
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_FLUSH_TX);
  setRxConfig();
  return ok;
}

void setSwitches(uint8_t sw1, uint8_t sw0) {
  if (g_xl9555) {
    uint8_t v = (uint8_t)(((sw0 & 1u) << 1) | (sw1 & 1u) | (1u << 3));  // rail on
    Wire.beginTransmission(0x22); Wire.write(0x02); Wire.write(v); Wire.endTransmission();
    return;
  }
#ifdef BOARD_T_EMBED
  digitalWrite(kC1101Sw1, sw1 ? HIGH : LOW);
  digitalWrite(kC1101Sw0, sw0 ? HIGH : LOW);
#else
  (void)sw1; (void)sw0;
#endif
}

bool setRxTuning(uint8_t bscfg, uint8_t foccfg, bool dc_off) {
  if (!radio_up) return false;
  g_bscfg = (bscfg == 0xFF) ? g_bscfg : bscfg;
  g_foccfg = (foccfg == 0xFF) ? g_foccfg : foccfg;
  g_dcfilt_off = dc_off;
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_IDLE);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_BSCFG, g_bscfg);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_FOCCFG, g_foccfg);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_MDMCFG2, (uint8_t)((g_dcfilt_off?0x80:0) | (g_mod_format << 4) | g_sync_mode));
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_FLUSH_RX);
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_RX);
  return true;
}

// Base-frequency offset for the CC1101's oscillator (FSCTRL0). The green
// 868 MHz modules are known to be out of spec; the E-Paper_Pricetags project
// reports 15..24 (up to 50) as the useful range. Both TX and RX shift.
bool setFreqOffset(int8_t offset) {
  if (!radio_up) return false;
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_IDLE);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_FSCTRL0, (uint8_t)offset);
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_FLUSH_RX);
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_RX);
  return true;
}

bool setModulation(uint8_t m) {
  if (!radio_up) return false;
  g_mod_format = (uint8_t)(m & 0x07);
  setRxConfig();
  return true;
}

bool setSync(uint8_t s1, uint8_t s0, uint8_t mode) {
  if (!radio_up) return false;
  g_sync_mode = (uint8_t)(mode & 0x07);
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_IDLE);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_SYNC1, s1);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_SYNC0, s0);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_MDMCFG2, (uint8_t)((g_dcfilt_off?0x80:0) | (g_mod_format << 4) | g_sync_mode));
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_FLUSH_RX);
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_RX);
  return true;
}

bool setTune(float mhz, bool xtal27) {
  if (!radio_up) return false;
  if (!xtal27) {
    radio.setFrequency(mhz);
  } else {
    // Program the FREQ word as if the crystal were 27 MHz, so a 27 MHz module
    // actually lands on `mhz`. Rate/deviation stay 26-based, which is within the
    // CC1101 bit-sync tolerance and irrelevant for an RSSI presence test.
    uint32_t fw = (uint32_t)((double)mhz * 1.0e6 * 65536.0 / 27.0e6 + 0.5);
    radio.SPIsendCommand(RADIOLIB_CC1101_CMD_IDLE);
    radio.SPIwriteRegister(RADIOLIB_CC1101_REG_FREQ2, (uint8_t)((fw >> 16) & 0xFF));
    radio.SPIwriteRegister(RADIOLIB_CC1101_REG_FREQ1, (uint8_t)((fw >> 8) & 0xFF));
    radio.SPIwriteRegister(RADIOLIB_CC1101_REG_FREQ0, (uint8_t)(fw & 0xFF));
  }
  setRxConfig();
  return true;
}

// Read the RSSI register live. RadioLib's getRSSI() returns a cached value in
// packet mode (only refresh()ed by readData(), which we do not use), so it would
// always report raw 0 / -74 dBm. Read the status register directly instead.
int8_t readRssiDbm() {
  int16_t v = radio.SPIreadRegister(RADIOLIB_CC1101_REG_RSSI);
  if (v >= 128) v -= 256;
  return (int8_t)(v / 2 - 74);
}

// Tight blocking RSSI sampler: poll the RSSI register as fast as SPI allows for
// `ms` and return the strongest value. A 100 kbit/s tag burst lasts a few ms, so
// this catches it even when the main loop is busy.
int8_t sampleRssiPeak(uint32_t ms) {
  int8_t peak = -128;
  uint32_t t0 = millis();
  do {
    int8_t r = readRssiDbm();
    if (r > peak) peak = r;
  } while ((uint32_t)(millis() - t0) < ms);
  return peak;
}

// Raw capture with sync disabled: wait for carrier (RSSI), flush the noise, then
// grab ~4 ms of the demodulated bit stream. Byte alignment is arbitrary, but the
// 0x7E preamble lets us recover it offline.
int rawCapture(uint8_t* out, int cap) {
  if (!radio_up) return 0;
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_IDLE);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_PKTCTRL0, 0x02);   // infinite, no CRC/white
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_PKTCTRL1, 0x00);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_MDMCFG2, (uint8_t)(g_mod_format << 4)); // no sync
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_FLUSH_RX);
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_RX);
  uint32_t t0 = millis();
  bool sig = false;
  while ((uint32_t)(millis() - t0) < 6000) {
    if (readRssiDbm() > -85) { sig = true; break; }
  }
  int n = 0;
  if (sig) {
    radio.SPIsendCommand(RADIOLIB_CC1101_CMD_FLUSH_RX);   // drop leading noise
    delay(4);
    uint8_t have = readStatus(RADIOLIB_CC1101_REG_RXBYTES) & 0x7F;
    uint8_t tmp[64];
    if (have > (uint8_t)sizeof tmp) have = sizeof tmp;
    if (have > cap) have = (uint8_t)cap;
    if (have) { radio.SPIreadRegisterBurst(RADIOLIB_CC1101_REG_FIFO, have, tmp); n = have; }
    memcpy(out, tmp, n);
  }
  setRxConfig();
  return n;
}

// Sync-disabled raw BIT capture: CC1101 synchronous serial mode outputs a bit
// clock on GDO0 and data on GDO2. Sample on clock edges after carrier appears and
// pack MSB-first bytes so we can inspect the real preamble/sync/bit order.
int rawBits(uint8_t* out, int maxbytes) {
  if (!radio_up) return 0;
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_IDLE);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_PKTCTRL0, 0x12);   // sync serial + infinite
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_PKTCTRL1, 0x00);
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_IOCFG0, 0x0B);     // GDO0 = serial clock
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_IOCFG2, 0x0C);     // GDO2 = serial data (sync)
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_MDMCFG2, (uint8_t)(g_mod_format << 4)); // no sync
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_FLUSH_RX);
  radio.SPIsendCommand(RADIOLIB_CC1101_CMD_RX);

  uint32_t t0 = millis();
  bool sig = false;
  while ((uint32_t)(millis() - t0) < 3500) {
    if (readRssiDbm() > -85) { sig = true; break; }
  }
  int nb = 0;
  if (sig) {
    uint8_t acc = 0, cnt = 0;
    bool last = digitalRead(kC1101Gdo0);
    uint32_t t1 = micros();
    while (nb < maxbytes && (uint32_t)(micros() - t1) < 20000) {
      bool c = digitalRead(kC1101Gdo0);
      if (!c && last) {          // falling edge
        acc = (uint8_t)((acc << 1) | (digitalRead(kC1101Gdo2) ? 1 : 0));
        if (++cnt == 8) { out[nb++] = acc; acc = 0; cnt = 0; }
      }
      last = c;
    }
  }
  setRxConfig();
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_IOCFG0, 0x2E);  // GDO0 high-Z
  radio.SPIwriteRegister(RADIOLIB_CC1101_REG_IOCFG2, 0x0E);  // GDO2 carrier sense
  return nb;
}

int8_t lastRssi() { return last_rssi; }
int8_t rssiNow() { return radio_up ? readRssiDbm() : -128; }

uint8_t fifoStat() { return radio_up ? (readStatus(RADIOLIB_CC1101_REG_RXBYTES) & 0x7F) : 0; }
uint8_t marcStatus() { return radio_up ? readStatus(RADIOLIB_CC1101_REG_MARCSTATE) : 0; }
uint8_t pktStatus() { return radio_up ? readStatus(RADIOLIB_CC1101_REG_PKTSTATUS) : 0; }
bool hasXl9555() { return g_xl9555; }

void diag(char* out, size_t cap) {
  if (!radio_up) { snprintf(out, cap, "cc1101 down, err=%d\n", (int)last_error); return; }
  uint32_t fw = ((uint32_t)radio.SPIreadRegister(RADIOLIB_CC1101_REG_FREQ2) << 16) |
                ((uint32_t)radio.SPIreadRegister(RADIOLIB_CC1101_REG_FREQ1) << 8) |
                 (uint32_t)radio.SPIreadRegister(RADIOLIB_CC1101_REG_FREQ0);
  uint32_t khz = (uint32_t)(((uint64_t)fw * 26000ULL / (1ULL << 16) + 0));
  snprintf(out, cap,
           "diag freq=%06lx %lu.%03luMHz mdm4=%02x mdm3=%02x mdm2=%02x mdm1=%02x mdm0=%02x "
           "dev=%02x mcs0=%02x mcs1=%02x pkt0=%02x pkt1=%02x pktlen=%u "
           "marc=%02x pktst=%02x rssiraw=%u sw1=%d sw0=%d pwr=%d xl=%d\n",
           (unsigned long)fw, (unsigned long)(khz / 1000), (unsigned long)(khz % 1000),
           radio.SPIreadRegister(RADIOLIB_CC1101_REG_MDMCFG4),
           radio.SPIreadRegister(RADIOLIB_CC1101_REG_MDMCFG3),
           radio.SPIreadRegister(RADIOLIB_CC1101_REG_MDMCFG2),
           radio.SPIreadRegister(RADIOLIB_CC1101_REG_MDMCFG1),
           radio.SPIreadRegister(RADIOLIB_CC1101_REG_MDMCFG0),
           radio.SPIreadRegister(RADIOLIB_CC1101_REG_DEVIATN),
           radio.SPIreadRegister(RADIOLIB_CC1101_REG_MCSM0),
           radio.SPIreadRegister(RADIOLIB_CC1101_REG_MCSM1),
           radio.SPIreadRegister(RADIOLIB_CC1101_REG_PKTCTRL0),
           radio.SPIreadRegister(RADIOLIB_CC1101_REG_PKTCTRL1),
           (unsigned)radio.SPIreadRegister(RADIOLIB_CC1101_REG_PKTLEN),
           (unsigned)readStatus(RADIOLIB_CC1101_REG_MARCSTATE),
           (unsigned)readStatus(RADIOLIB_CC1101_REG_PKTSTATUS),
           (unsigned)readStatus(RADIOLIB_CC1101_REG_RSSI),
#ifdef BOARD_T_EMBED
           digitalRead(kC1101Sw1), digitalRead(kC1101Sw0), digitalRead(kC1101Power)
#else
           -1, -1, -1
#endif
           , g_xl9555 ? 1 : 0);
}

}  // namespace cc1101
