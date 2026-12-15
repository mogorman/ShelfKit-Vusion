//
// hub.cpp - the ShelfKit hub engine on the ESP32-S3, over the CC1101.
//
// Port of Vusion-Hub/src/main.c: the same host line protocol and the same
// ShelfLink request/response state machine, on a polled CC1101 radio. The
// air frame + CRC are sl_frame.c; the radio driver is cc1101.cpp.
//
// BRING-UP NOTE (needs the radio on the bench, see cc1101.cpp): the CC1101
// register values and the fixed-length/append-sync framing are a documented
// starting point. The frame bytes themselves are host-verified (sl_frame test).
//
#include <Arduino.h>
#include <string.h>

#include "hub.h"
#include "sl_frame.h"
#include "cc1101.h"
#include "hub_pins.h"

namespace {

// Application payload field indices (mirror Shared/firmware/shelflink/inc/shelfmsg.h).
const uint8_t SM_RSP_CMD = 0, SM_RSP_RSSI = 1, SM_RSP_DELAY = 2;
const uint8_t SM_RSP_LEN = 3;
const uint8_t SM_CMD_NONE = 0, SM_CMD_DATA = 1;
const uint8_t SM_POLL_UPTIME_LO = 0, SM_POLL_UPTIME_HI = 1, SM_POLL_ATTEMPTS = 2,
              SM_POLL_RSSI = 3, SM_POLL_VDD_LO = 4, SM_POLL_VDD_HI = 5,
              SM_POLL_IMGCHK_LO = 6, SM_POLL_IMGCHK_HI = 7, SM_POLL_LEN = 8;
const uint8_t SM_OP_FLASH_DATA = 10;

// ── output ring (hub log lines -> the host) ─────────────────────────────────
constexpr size_t OUT_CAP = 4096;
uint8_t out_buf[OUT_CAP];
size_t out_head = 0, out_tail = 0;   // head = write, tail = read

void out_put(const char* s) {
  size_t n = strlen(s);
  size_t i;
  for (i = 0; i < n; i++) {
    size_t next = (out_head + 1) % OUT_CAP;
    if (next == out_tail) break;   // full: drop the rest (a line is a burst)
    out_buf[out_head] = (uint8_t)s[i];
    out_head = next;
  }
}
void hex16(char* d, uint16_t v) { sprintf(d, "%04x", v); }
void hex8(char* d, uint8_t v) { sprintf(d, "%02x", v); }

// RX debug (bring-up): one line per raw radio packet when rx_verbose is on -
// the first bytes, the FIFO depth + radio state at the moment it was read, the
// signal level, and the disposition (ok / drop:*). Lets us see whether the
// CC1101 is hearing the tags and, when a frame is dropped, which check (len /
// crc / addr) rejected it. Counters always advance; the log line only does when
// verbose.
uint32_t rx_raw = 0, rx_badlen = 0, rx_badcrc = 0, rx_badaddr = 0, rx_ok = 0;
bool rx_verbose = false;
// Last-8 raw-capture ring: every post-sync slot is stored regardless of
// verbose, so a one-shot dump (on RXdbg-on) shows what actually hit the radio
// plus, per frame, the FIFO depth, MARCSTATE and PKTSTATUS (SFD/PQT/CRC bits).
struct RxHist { uint8_t b[C1101_PKTLEN]; uint8_t n; uint8_t fifo; uint8_t marc; uint8_t pkt; int8_t rssi; };
RxHist hist[8];
uint8_t hist_i = 0;
void hist_push(const uint8_t* w, uint8_t n, uint8_t fifo, uint8_t marc, uint8_t pkt) {
  RxHist h;
  h.n = (n > C1101_PKTLEN) ? C1101_PKTLEN : n;
  memcpy(h.b, w, h.n);
  h.fifo = fifo;
  h.marc = marc;
  h.pkt = pkt;
  h.rssi = cc1101::lastRssi();
  hist[hist_i] = h;
  hist_i = (uint8_t)((hist_i + 1) & 7);
}
void rx_dbg(const uint8_t* w, uint8_t n, uint8_t fifo, uint8_t marc, uint8_t pkt, const char* tag) {
  if (!rx_verbose) return;
  char b[64], t[3];
  out_put("RX ");
  for (uint8_t i = 0; i < n && i < C1101_PKTLEN; i++) { snprintf(t, sizeof t, "%02x", w[i]); out_put(t); out_put(" "); }
  snprintf(b, sizeof b, " fifo=%d marc=%02X pkt=%02X rssi=%d %s", (int)fifo, (int)marc, (int)pkt, (int)cc1101::lastRssi(), tag);
  out_put(b); out_put("\n");
}
void dump_hist() {
  char b[96], t[3];
  out_put("RXHIST last8 (fifo=RXBYTES marc=MARCSTATE pkt=PKTSTATUS rssi=dBm):\n");
  bool any = false;
  for (int i = 0; i < 8; i++) {
    const RxHist& h = hist[(hist_i + i) & 7];
    if (h.n == 0) continue;
    any = true;
    out_put("  ");
    for (uint8_t j = 0; j < h.n; j++) { snprintf(t, sizeof t, "%02x", h.b[j]); out_put(t); }
    snprintf(b, sizeof b, " fifo=%d marc=%02X pkt=%02X rssi=%d\n", (int)h.fifo, (int)h.marc, (int)h.pkt, (int)h.rssi);
    out_put(b);
  }
  if (!any) out_put("  (none captured yet)\n");
}

// ── the link layer (mirrors shelflink.c, polled instead of wtimer) ──────────
enum { L_IDLE, L_WAIT, L_BACKOFF };
uint8_t l_state = L_IDLE;
uint8_t l_attempts = 0;
uint8_t l_seq = 0;
uint16_t l_req_dst = 0;
uint32_t l_t_wait = 0, l_t_backoff = 0;
uint8_t l_slf[SLF_HDR_LEN + SLF_MAX_PAYLOAD];   // the sl frame being (re)sent
uint8_t l_slf_len = 0;
uint8_t l_net = HUB_NET_ID;

// A received sl frame, for the duration of on_rx().
struct Rx {
  uint8_t type, flags, seq, dup, dlen;
  uint16_t src;
  int16_t rssi;
  const uint8_t* data;
};
struct Done {
  uint8_t result, attempts;
};
void (*on_rx_cb)(const Rx*) = 0;
void (*on_done_cb)(const Done*) = 0;

// Dedupe table (mirror sl_proto.c): last seq per source, 8 slots, round-robin.
struct Peer { uint16_t src; uint8_t seq; uint8_t used; };
Peer peers[8];
uint8_t peer_next = 0;
uint8_t dedupe(uint16_t src, uint8_t seq) {
  for (int i = 0; i < 8; i++) {
    if (peers[i].used && peers[i].src == src) {
      if (peers[i].seq == seq) return 1;
      peers[i].seq = seq;
      return 0;
    }
  }
  peers[peer_next].src = src;
  peers[peer_next].seq = seq;
  peers[peer_next].used = 1;
  peer_next = (uint8_t)((peer_next + 1) % 8);
  return 0;
}

bool radio_up = false;

void link_finish(uint8_t result) {
  l_state = L_IDLE;
  Done d;
  d.result = result;
  d.attempts = l_attempts;
  if (on_done_cb) on_done_cb(&d);
}

// Transmit the pending sl frame (set the retry flag on re-sends) and open the
// response window.
void link_attempt() {
  uint8_t wire[SLF_WIRE_MAX];
  uint8_t n;
  l_attempts++;
  if (l_attempts > 1) l_slf[1] |= SLF_F_RETRY;
  n = slf_wire_pack(wire, l_req_dst, l_net, l_slf, l_slf_len);
  if (radio_up) cc1101::sendFrame(wire, n);
  l_state = L_WAIT;
  l_t_wait = millis();
}

// One-shot answer to a received request: same sequence, to the requester.
bool link_reply(uint16_t dst, uint8_t type, const uint8_t* payload, uint8_t len, uint8_t seq) {
  uint8_t slf[SLF_HDR_LEN + SLF_MAX_PAYLOAD];
  uint8_t wire[SLF_WIRE_MAX];
  uint8_t n;
  n = slf_build(slf, type, 0, HUB_NODE_ID, seq, payload, len);
  if (!n) return false;
  n = slf_wire_pack(wire, dst, l_net, slf, n);
  if (!radio_up) return false;
  return cc1101::sendFrame(wire, n);
}

// Start a reliable request (POLL or DATA). Returns SL_OK / 1(busy) / 2(invalid).
uint8_t link_send(uint16_t dst, uint8_t type, const uint8_t* payload, uint8_t len) {
  if (l_state != L_IDLE) return 1;
  if (type != SLF_T_POLL && type != SLF_T_DATA) return 2;
  if (!radio_up) return 3;
  l_seq++;
  l_slf_len = slf_build(l_slf, type, 0, HUB_NODE_ID, l_seq, payload, len);
  if (!l_slf_len) return 2;
  l_req_dst = dst;
  l_attempts = 0;
  link_attempt();
  return 0;
}

bool link_busy() { return l_state != L_IDLE; }

// ── host line protocol (mirror Vusion-Hub main.c) ───────────────────────────
uint16_t prearmed[4];
uint16_t armed_src = 0;
uint8_t armed_seq = 0;
uint8_t delay_hint = 0;

// Batch state (mirror main.c).
uint8_t blk_raw[HUB_BLK_MAX_BYTES];
uint16_t blk_off[HUB_BLK_MAX_FRAMES];
uint8_t blk_len[HUB_BLK_MAX_FRAMES];
uint8_t blk_n = 0, blk_i = 0;
uint8_t blk_active = 0, blk_att = 0;
uint16_t blk_dst = 0;
uint16_t cmd_dst = 0;

void batch_step();

int8_t hexval(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

void log_banner() {
  out_put("*** ShelfKit hub, node 0001 net 5a radio=cc1101 batch=1 fw=0.0.0-1\n");
}

void log_rx(const Rx* rx) {
  char h[8], b[48];
  out_put(rx->type == SLF_T_POLL ? "POLL" : "DATA");
  out_put(" src="); hex16(h, rx->src); out_put(h);
  out_put(" seq="); hex8(b, rx->seq); out_put(b);
  out_put(" rssi="); snprintf(b, sizeof b, "%d", (int)rx->rssi); out_put(b);
  if (rx->flags & SLF_F_RETRY) out_put(" retry");
  if (rx->dup) out_put(" dup");
  if (rx->type == SLF_T_DATA && rx->dlen > 0 && rx->data[0] == SM_OP_FLASH_DATA) {
    out_put(" flash=");
    for (uint8_t i = 1; i < rx->dlen; i++) { hex8(b, rx->data[i]); out_put(b); }
  }
  if (rx->type == SLF_T_POLL && rx->dlen >= 4) {
    uint16_t up = (uint16_t)rx->data[SM_POLL_UPTIME_LO] | ((uint16_t)rx->data[SM_POLL_UPTIME_HI] << 8);
    snprintf(b, sizeof b, " up=%us att=%d hubrssi=%d", up, rx->data[SM_POLL_ATTEMPTS],
             (int8_t)rx->data[SM_POLL_RSSI]);
    out_put(b);
    if (rx->dlen >= SM_POLL_LEN) {
      uint16_t vdd = (uint16_t)rx->data[SM_POLL_VDD_LO] | ((uint16_t)rx->data[SM_POLL_VDD_HI] << 8);
      uint16_t chk = (uint16_t)rx->data[SM_POLL_IMGCHK_LO] | ((uint16_t)rx->data[SM_POLL_IMGCHK_HI] << 8);
      snprintf(b, sizeof b, " vdd=%04x imgchk=%04x", vdd, chk);
      out_put(b);
    }
  }
  out_put("\n");
}

void on_app_rx(const Rx* rx) {
  if (rx->type == SLF_T_POLL) {
    uint8_t rsp[SM_RSP_LEN] = {0, 0, 0};
    char h[8], b[4];
    for (int i = 0; i < 4; i++) {
      if (prearmed[i] == rx->src) {
        prearmed[i] = 0;
        rsp[SM_RSP_CMD] = SM_CMD_DATA;
        armed_src = rx->src;
        armed_seq = rx->seq;
        break;
      }
    }
    if (rx->dup && rx->src == armed_src && rx->seq == armed_seq)
      rsp[SM_RSP_CMD] = SM_CMD_DATA;
    rsp[SM_RSP_RSSI] = (uint8_t)(int8_t)rx->rssi;
    rsp[SM_RSP_DELAY] = delay_hint;
    link_reply(rx->src, SLF_T_POLL_RSP, rsp, SM_RSP_LEN, rx->seq);
    out_put("RSP "); hex16(h, rx->src); out_put(h);
    out_put(" cmd="); hex8(b, rsp[SM_RSP_CMD]); out_put(b); out_put("\n");
  }
  log_rx(rx);
}

void on_app_done(const Done* done) {
  char h[8], b[24];
  if (blk_active) {
    if (done->attempts > blk_att) blk_att = done->attempts;
    if (done->result != 0) {
      snprintf(b, sizeof b, "BAT %u/%u no ack\n", blk_i + 1, blk_n);
      out_put(b);
      out_put("SENT "); hex16(h, blk_dst); out_put(h);
      snprintf(b, sizeof b, " fail att=%u\n", blk_att); out_put(b);
      blk_active = 0;
      return;
    }
    blk_i++;
    batch_step();
    return;
  }
  out_put("SENT "); hex16(h, cmd_dst); out_put(h);
  snprintf(b, sizeof b, " %s att=%u\n", done->result == 0 ? "ok" : "fail", done->attempts);
  out_put(b);
}

void batch_step() {
  if (blk_i >= blk_n) {
    char h[8], b[24];
    out_put("SENT "); hex16(h, blk_dst); out_put(h);
    snprintf(b, sizeof b, " ok att=%u\n", blk_att); out_put(b);
    blk_active = 0;
    return;
  }
  uint8_t r = link_send(blk_dst, SLF_T_DATA, &blk_raw[blk_off[blk_i]], blk_len[blk_i]);
  if (r == 1) return;              // busy: the main loop will try again
  if (r != 0) { out_put("ERR send\n"); blk_active = 0; }
}

void cmd_send(const char* line, uint16_t line_len) {
  uint16_t digits = (uint16_t)(line_len - 1);
  uint8_t cmd_buf[2 + SLF_MAX_PAYLOAD + 1];
  uint8_t sum = 0, i, n;
  uint16_t dst;
  int8_t hi, lo;
  if (digits < 6 || (digits & 1)) { out_put("ERR len\n"); return; }
  if (blk_active) { out_put("ERR busy\n"); return; }
  n = (uint8_t)(digits / 2);
  if (n > sizeof cmd_buf) { out_put("ERR len\n"); return; }
  for (i = 0; i < n; i++) {
    hi = hexval(line[1 + 2 * i]); lo = hexval(line[2 + 2 * i]);
    if (hi < 0 || lo < 0) { out_put("ERR hex\n"); return; }
    cmd_buf[i] = (uint8_t)((hi << 4) | lo);
    sum += cmd_buf[i];
  }
  if (sum) { out_put("ERR chk\n"); return; }
  dst = (uint16_t)cmd_buf[0] | ((uint16_t)cmd_buf[1] << 8);
  if (dst == HUB_NODE_ID || dst == 0) { out_put("ERR addr\n"); return; }
  uint8_t r = link_send(dst, SLF_T_DATA, cmd_buf + 2, (uint8_t)(n - 3));
  if (r == 0) { cmd_dst = dst; return; }
  out_put(r == 1 ? "ERR busy\n" : "ERR send\n");
}

void cmd_batch(const char* line, uint16_t line_len) {
  uint16_t digits = (uint16_t)(line_len - 1);
  uint16_t n, i, off = 3;
  uint8_t sum = 0;
  int8_t hi, lo;
  if (blk_active) { out_put("ERR busy\n"); return; }
  if (digits < 8 || (digits & 1)) { out_put("ERR len\n"); return; }
  n = (uint16_t)(digits / 2);
  if (n > sizeof blk_raw) { out_put("ERR len\n"); return; }
  for (i = 0; i < n; i++) {
    hi = hexval(line[1 + 2 * i]); lo = hexval(line[2 + 2 * i]);
    if (hi < 0 || lo < 0) { out_put("ERR hex\n"); return; }
    blk_raw[i] = (uint8_t)((hi << 4) | lo);
    sum += blk_raw[i];
  }
  if (sum) { out_put("ERR chk\n"); return; }
  blk_dst = (uint16_t)blk_raw[0] | ((uint16_t)blk_raw[1] << 8);
  if (blk_dst == HUB_NODE_ID || blk_dst == 0) { out_put("ERR addr\n"); return; }
  blk_n = blk_raw[2];
  if (blk_n == 0 || blk_n > HUB_BLK_MAX_FRAMES) { out_put("ERR len\n"); return; }
  for (i = 0; i < blk_n; i++) {
    uint8_t len = blk_raw[off];
    if (off >= n || len == 0 || len > SLF_MAX_PAYLOAD ||
        (uint16_t)off + 1u + len > (uint16_t)(n - 1)) {
      out_put("ERR len\n"); return;
    }
    blk_len[i] = len;
    blk_off[i] = (uint16_t)(off + 1);
    off = (uint16_t)(off + 1 + len);
  }
  if (off != (uint16_t)(n - 1)) { out_put("ERR len\n"); return; }
  blk_i = 0; blk_att = 0; blk_active = 1;
  batch_step();
}

char line[HUB_LINE_MAX];
uint16_t line_len = 0;
uint8_t line_overflow = 0;

void host_line() {
  if (line_overflow) {
    out_put("ERR len\n");
  } else if (line_len) {
    if (line[0] == 'P') out_put("PONG\n");
    else if (line[0] == 'V') log_banner();
    else if (line[0] == 'Q') {
      if (line_len >= 5) {
        int8_t a0 = hexval(line[1]), a1 = hexval(line[2]), a2 = hexval(line[3]), a3 = hexval(line[4]);
        if (a0 >= 0 && a1 >= 0 && a2 >= 0 && a3 >= 0) {
           uint16_t who = (uint16_t)((a0 << 12) | (a1 << 8) | (a2 << 4) | a3);
           int slot = 4;
           for (int i = 0; i < 4; i++)
             if (prearmed[i] == 0 || prearmed[i] == who) { prearmed[i] = who; slot = i; break; }
            out_put(slot == 4 ? "ERR full\n" : "OK data\n");
        } else out_put("ERR hex\n");
      } else out_put("ERR hex\n");
    } else if (line[0] == 'L') {
      if (line_len >= 3) {
        int8_t hi = hexval(line[1]), lo = hexval(line[2]);
        if (hi >= 0 && lo >= 0) { delay_hint = (uint8_t)((hi << 4) | lo); out_put("OK delay\n"); }
        else out_put("ERR hex\n");
      } else out_put("ERR hex\n");
    } else if (line[0] == 'F') {
      if (line_len >= 3) {
        int8_t hi = hexval(line[1]), lo = hexval(line[2]);
        if (hi >= 0 && lo >= 0) {
          int8_t v = (int8_t)((hi << 4) | lo);
          out_put(cc1101::setFreqOffset(v) ? "OK freq\n" : "ERR freq\n");
        } else out_put("ERR hex\n");
      } else out_put("ERR hex\n");
    } else if (line[0] == 'W') {
      // Bring-up: synchronously capture raw demodulated bits for the AX5043
      // FEC/HDLC software decoder. The call blocks until a burst appears or 6 s.
      static uint8_t raw[256];
      int n = cc1101::rawBits(raw, sizeof raw);
      out_put("RAW ");
      char hx[3];
      for (int i = 0; i < n; i++) {
        snprintf(hx, sizeof hx, "%02x", raw[i]);
        out_put(hx);
      }
      out_put("\n");
    } else if (line[0] == 'S') cmd_send(line, line_len);
    else if (line[0] == 'B') cmd_batch(line, line_len);
    else out_put("ERR cmd\n");   // D (panel) / T (probe) need the AX8052 board, not the ESP32
  }
  line_len = 0;
  line_overflow = 0;
}


// ── bring-up sync sweep ─────────────────────────────────────────────────────
// The CC1101 RX front end is confirmed (868.3 MHz, SW 0/1, ~-54 dBm), but the
// tag's frames do not sync/parse. Try the plausible sync byte/bit orders and
// detection modes and report post-sync captures, plausible lengths, and parses.
struct SyncCfg { uint8_t mod, s1, s0, mode, bscfg, foccfg; bool dc; const char* label; };
const SyncCfg kSyncs[] = {
  {0, 0xCC, 0xAA, 4, 0xFF, 0xFF, false, "np16"},
  {0, 0xCC, 0xAA, 4, 0x6F, 0xFF, false, "np16bs6F"},
  {0, 0xCC, 0xAA, 4, 0x6F, 0xFF, true,  "np16bs6Fdc"},
  {0, 0xCC, 0xAA, 4, 0x4C, 0xFF, false, "np16bs4C"},
  {0, 0xCC, 0xAA, 4, 0x8C, 0xFF, false, "np16bs8C"},
  {0, 0xCC, 0xAA, 4, 0xFF, 0x16, false, "np16fo16"},
  {0, 0xCC, 0xAA, 4, 0xFF, 0x56, false, "np16fo56"},
  {0, 0xCC, 0xAA, 2, 0xFF, 0xFF, false, "pre16"},
};
const uint8_t kSyncN = sizeof(kSyncs) / sizeof(kSyncs[0]);
uint8_t sync_i = 0;
uint32_t sync_t = 0;
uint32_t sync_frames = 0, sync_oklen = 0, sync_parsed = 0;
int16_t sync_peak = -128;
uint8_t sync_b[12]; uint8_t sync_bn = 0;
bool sync_started = false;

void sync_apply() {
  const SyncCfg& c = kSyncs[sync_i];
  cc1101::setSwitches(0, 1);
  cc1101::setTune(868.3f, false);
  cc1101::setModulation(c.mod);
  cc1101::setSync(c.s1, c.s0, c.mode);
  cc1101::setRxTuning(c.bscfg, c.foccfg, c.dc);
  sync_frames = sync_oklen = sync_parsed = 0;
  sync_peak = -128;
  sync_bn = 0;
  sync_t = millis();
  char b[64];
  snprintf(b, sizeof b, "SYNC %u/%u %s\n", (unsigned)(sync_i + 1), (unsigned)kSyncN, c.label);
  out_put(b);
}

void sweep_step(uint32_t now) {
  (void)now;
  if (!sync_started) { sync_started = true; sync_i = 0; sync_apply(); }
  uint32_t t = millis();
  while ((uint32_t)(millis() - t) < 40) {
    uint8_t wire[C1101_PKTLEN];
    int got = cc1101::pollFrame(wire, sizeof wire);
    if (got > 0) {
      if (sync_frames == 0) {
        sync_bn = (got > 12) ? 12 : (uint8_t)got;
        memcpy(sync_b, wire, sync_bn);
      }
      sync_frames++;
      uint8_t n = (uint8_t)(wire[0] + 2);
      if (n >= SLF_WIRE_MIN && n <= SLF_WIRE_MAX && n <= (uint8_t)got) {
        sync_oklen++;
        uint16_t dst; uint8_t net; struct slf_frame f;
        if (slf_wire_unpack(wire, n, &dst, &net, &f)) sync_parsed++;
      }
    }
    int8_t p = cc1101::rssiNow();
    if ((int16_t)p > sync_peak) sync_peak = p;
  }
  if ((uint32_t)(millis() - sync_t) >= 3000) {
    const SyncCfg& c = kSyncs[sync_i];
    char b[96];
    snprintf(b, sizeof b, "  %s peak=%d fr=%lu len=%lu ok=%lu b=", c.label, (int)sync_peak,
             (unsigned long)sync_frames, (unsigned long)sync_oklen, (unsigned long)sync_parsed);
    out_put(b);
    for (uint8_t j = 0; j < sync_bn; j++) { char t[3]; snprintf(t, sizeof t, "%02x", sync_b[j]); out_put(t); }
    out_put("\n");
    sync_i = (uint8_t)((sync_i + 1) % kSyncN);
    sync_apply();
  }
}

void sweep_reset() { sync_started = false; }

// One main-loop step: host line, batch, link timeouts/retries, radio RX.
void step() {
  uint32_t now = millis();

  // Radio hot-plug recover: the bench CC1101 intermittently drops off SPI
  // (reads 0x00/0xFF) until reseated. While it is down, re-probe once a second
  // and report the part/version so a reseat is visible in the live UART log.
  if (!radio_up) {
    static uint32_t t_probe = 0;
    if ((uint32_t)(now - t_probe) >= 1000) {
      t_probe = now;
      int mu = -1, md = -1;
      cc1101::lineProbe(&mu, &md);
      char b[96];
      snprintf(b, sizeof b, "probe part=%02x ver=%02x miso pu=%d pd=%d err=%d\n",
               (unsigned)cc1101::partNumber(), (unsigned)cc1101::version(),
               mu, md, (int)cc1101::lastError());
      out_put(b);
      radio_up = cc1101::begin();
      if (radio_up) {
        snprintf(b, sizeof b, "radio ok, cc1101 part=%02x ver=%02x xl=%d, listening\n",
                 (unsigned)cc1101::partNumber(), (unsigned)cc1101::version(),
                 cc1101::hasXl9555() ? 1 : 0);
        out_put(b);
      }
    }
  }

  // Link: in-flight request timeout -> retry / give up.
  if (l_state == L_WAIT && (uint32_t)(now - l_t_wait) >= HUB_RSP_TIMEOUT_MS) {
    if (l_attempts >= HUB_MAX_ATTEMPTS) link_finish(4);   // NORESPONSE
    else {
      uint16_t ms = 5 + (uint16_t)(random() % ((uint16_t)HUB_BACKOFF_MS * l_attempts + 1));
      l_state = L_BACKOFF;
      l_t_backoff = now + ms;
    }
  } else if (l_state == L_BACKOFF && (uint32_t)(now - l_t_backoff) >= 0) {
    link_attempt();
  }

  if (rx_verbose && radio_up) {
    sweep_step(now);
  } else {
  // Radio RX. pollFrame() hands back one complete post-sync capture slot
  // (C1101_PKTLEN bytes) or 0. The real AX5043 frame is the leading (len + 2)
  // bytes; anything after that is receiver noise and is ignored.
  while (radio_up) {
    uint8_t wire[C1101_PKTLEN];
    int got = cc1101::pollFrame(wire, sizeof wire);
    if (got <= 0) break;
    uint8_t fifo = cc1101::fifoStat();
    uint8_t marc = cc1101::marcStatus();
    uint8_t pkt  = cc1101::pktStatus();
    rx_raw++;
    hist_push(wire, (uint8_t)got, fifo, marc, pkt);   // keep the last 8 for a dump
    if (got < SLF_WIRE_MIN) { rx_badlen++; rx_dbg(wire, (uint8_t)got, fifo, marc, pkt, "drop:short"); continue; }
    // [0] = length (counts itself + addr + slf, not CRC); real frame = len + 2.
    uint8_t n = (uint8_t)(wire[0] + 2);
    if (n < SLF_WIRE_MIN || n > SLF_WIRE_MAX || n > (uint8_t)got) {
      rx_badlen++; rx_dbg(wire, (uint8_t)got, fifo, marc, pkt, "drop:len"); continue;
    }
    uint16_t dst; uint8_t net; struct slf_frame f;
    if (!slf_wire_unpack(wire, n, &dst, &net, &f)) { rx_badcrc++; rx_dbg(wire, (uint8_t)got, fifo, marc, pkt, "drop:crc"); continue; }
    if (net != l_net || dst != HUB_NODE_ID) { rx_badaddr++; rx_dbg(wire, (uint8_t)got, fifo, marc, pkt, "drop:addr"); continue; }
    rx_ok++;
    rx_dbg(wire, n, fifo, marc, pkt, "ok");   // software address+net filter passed; log before dispatch
    Rx rx;
    rx.type = f.type; rx.flags = f.flags; rx.src = f.src; rx.seq = f.seq;
    rx.dlen = f.dlen; rx.data = f.data; rx.rssi = cc1101::lastRssi();
    rx.dup = 0;
    switch (f.type) {
      case SLF_T_POLL_RSP:
      case SLF_T_ACK:
        if (l_state != L_IDLE && f.src == l_req_dst && f.seq == l_seq)
          link_finish(0);
        break;
      case SLF_T_POLL:
      case SLF_T_DATA:
        rx.dup = dedupe(f.src, f.seq);
        if (f.type == SLF_T_DATA) {
          link_reply(f.src, SLF_T_ACK, 0, 0, f.seq);   // ack before the app, dups too
          if (rx.dup) break;
        }
        if (on_rx_cb) on_rx_cb(&rx);
        break;
    }
  }

  // RSSI watch (bring-up): while RX debug is on, sample the channel RSSI and
  // print the peak every 2 s (and the capture count). A tag transmitting in
  // range lifts the peak well above the ~-74 dBm floor; if the peak never moves
  // the tag is not being heard at all (frequency, antenna path or TX), which is
  // a different problem from a bad frame.
  static uint32_t rssi_s = 0, rssi_t = 0;
  static int16_t rssi_peak = -32768;
  if (rx_verbose && radio_up) {
    if ((uint32_t)(now - rssi_s) >= 1) {          // sample ~1 kHz
      int8_t r = cc1101::rssiNow();                // live channel RSSI (dBm)
      if ((int16_t)r > rssi_peak) rssi_peak = r;
      rssi_s = now;
    }
    if ((uint32_t)(now - rssi_t) >= 5000) {
      char b[80];
      snprintf(b, sizeof b, "RXSIG peak=%d dBm cs=%lu cap=%lu ok=%lu marc=%02X\n",
               (int)rssi_peak, (unsigned long)cc1101::carrierEvents(),
               (unsigned long)rx_raw, (unsigned long)rx_ok,
               (unsigned)cc1101::marcStatus());
      out_put(b);
      rssi_peak = -32768;
      rssi_t = now;
    }
  }
  }

  if (blk_active && l_state == L_IDLE) batch_step();   // retry a busy batch frame
}

}  // namespace

namespace hub {

bool begin() {
  on_rx_cb = on_app_rx;
  on_done_cb = on_app_done;
  memset(peers, 0, sizeof peers);
  memset(prearmed, 0, sizeof prearmed);
  {
    uint8_t bp = 0, bv = 0;
    int mu = -1, md = -1;
    cc1101::bitbangProbe(&bp, &bv);
    cc1101::lineProbe(&mu, &md);
    char b[128];
    snprintf(b, sizeof b,
             "pins sck=%d miso=%d mosi=%d csn=%d gdo0=%d gdo2=%d bitbang part=%02x ver=%02x miso pu=%d pd=%d\n",
             kC1101Sck, kC1101Miso, kC1101Mosi, kC1101Csn, kC1101Gdo0, kC1101Gdo2,
             (unsigned)bp, (unsigned)bv, mu, md);
    out_put(b);
  }
  radio_up = cc1101::begin();
  if (radio_up) {
    char b[64];
    snprintf(b, sizeof b, "radio ok, cc1101 part=%02x ver=%02x xl=%d, listening\n",
             (unsigned)cc1101::partNumber(), (unsigned)cc1101::version(),
             cc1101::hasXl9555() ? 1 : 0);
    out_put(b);
  } else {
    char b[96];
    snprintf(b, sizeof b, "radio init failed, no cc1101 (err=%d part=%02x ver=%02x)\n",
             (int)cc1101::lastError(), (unsigned)cc1101::partNumber(), (unsigned)cc1101::version());
    out_put(b);
  }
  log_banner();
  return radio_up;
}

void reannounce() { log_banner(); }

void feed(const uint8_t* p, size_t n) {
  size_t i;
  for (i = 0; i < n; i++) {
    char c = (char)p[i];
    if (c == '\n') host_line();
    else if (c != '\r') {
      if (line_len < sizeof line) line[line_len++] = c;
      else line_overflow = 1;
    }
  }
}

void loopStep() { step(); }

size_t take(uint8_t* buf, size_t cap) {
  size_t n = 0;
  while (out_tail != out_head && n < cap) {
    buf[n++] = out_buf[out_tail];
    out_tail = (out_tail + 1) % OUT_CAP;
  }
  return n;
}

bool busy() { return link_busy() || blk_active; }

bool rxDebugToggle() {
  rx_verbose = !rx_verbose;
  char b[80];
  snprintf(b, sizeof b, "RXdbg %s raw=%lu len=%lu crc=%lu addr=%lu ok=%lu\n",
           rx_verbose ? "on" : "off",
           (unsigned long)rx_raw, (unsigned long)rx_badlen, (unsigned long)rx_badcrc,
           (unsigned long)rx_badaddr, (unsigned long)rx_ok);
  out_put(b);
  if (rx_verbose) {
    sweep_reset();   // start the bring-up sweep from config 0
    {
      cc1101::setSwitches(0, 1);
      cc1101::setTune(868.3f, false);
      cc1101::setModulation(0);
      // Timestamped burst detector: tag = short bursts every ~2 s; a spur is continuous.
      cc1101::setSwitches(0, 1);
      cc1101::setTune(868.3f, false);
      cc1101::setModulation(0);
      uint32_t t0 = millis(); bool in = false; uint32_t bs = 0; int pk = -128; int n = 0;
      while ((uint32_t)(millis() - t0) < 6000 && n < 8) {
        int8_t r = cc1101::rssiNow();
        if (!in && r > -70) { in = true; bs = (uint32_t)(millis() - t0); pk = r; }
        else if (in) {
          if (r > pk) pk = r;
          if (r < -85) {
            char b[64];
            snprintf(b, sizeof b, "BURST t=%lu pk=%d dur=%lu\n",
                     (unsigned long)bs, pk, (unsigned long)((uint32_t)(millis() - t0) - bs));
            out_put(b); in = false; n++;
          }
        }
      }
    }
    char d[320];
    cc1101::diag(d, sizeof d);
    out_put(d);
    dump_hist();   // one-shot: dump the last 8 raw packets we captured
  } else {
    cc1101::setSwitches(0, 1);       // restore the 8683 band path
    cc1101::setTune(868.3f, false);  // and the normal 26 MHz tuning
    cc1101::setModulation(0);        // back to 2-FSK
    cc1101::setSync(0xCC, 0xAA, 2);  // no preamble, CCAA 16/16
  }
  return rx_verbose;
}

}  // namespace hub
