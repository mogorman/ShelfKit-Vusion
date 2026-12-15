//
// test_hub.cpp - host test for the CC1101 hub engine (hub.cpp), no hardware.
//
// Stubs the clock (g_ms) and the cc1101 radio, pulls in hub.cpp, and drives it
// through the real host line protocol: P->PONG, a tag POLL->POLL_RSP + log line,
// Q->pre-arm->cmd=1, S->reliable DATA->SENT ok (with a fake tag ACK), and a bad
// checksum -> ERR chk. Also proves the frames the hub puts on the air are the
// byte-exact sl_frame format (unpacked and field-checked).
//
// Build and run:
//   gcc  -std=c99   -Iinclude -c src/sl_frame.c -o /tmp/sl_frame.o
//   g++  -std=c++11 -Iinclude -Isrc -Itools/hubtest tools/test_hub.cpp /tmp/sl_frame.o -o /tmp/test_hub
//   /tmp/test_hub
#include <stdio.h>
#include <string.h>
#include "sl_frame.h"
#include "cc1101.h"
#include "hub.h"

uint32_t g_ms = 0;

// ── fake CC1101 radio ────────────────────────────────────────────────────────
static uint8_t tx_log[64][C1101_PKTLEN]; static int tx_n = 0;
static uint8_t rxq[16][C1101_PKTLEN];    static int rx_head = 0, rx_tail = 0;

namespace cc1101 {
bool begin() { return true; }
uint8_t partNumber() { return 0x42; }
bool rxReady() { return rx_head < rx_tail; }
int readPacket(uint8_t* buf) {
  if (rx_head >= rx_tail) return 0;
  memcpy(buf, rxq[rx_head++], C1101_PKTLEN);
  return C1101_PKTLEN;
}
bool sendFrame(const uint8_t* f, uint8_t len) {
  if (tx_n < 64) { memcpy(tx_log[tx_n], f, C1101_PKTLEN); tx_n++; }
  return true;
}
int8_t lastRssi() { return -35; }
}  // namespace cc1101

// Pull the engine in here, against the stubs above.
#include "hub.cpp"

// ── test helpers ─────────────────────────────────────────────────────────────
static int fails = 0;
#define CHECK(cond) do { if (!(cond)) { printf("FAIL %s:%d  %s\n", __FILE__, __LINE__, #cond); fails = 1; } } while (0)

// Pack a tag->hub sl frame, pad to 43, queue it for the hub to receive.
static void push_rx(uint8_t type, uint16_t src, uint8_t seq, const uint8_t* data, uint8_t dlen) {
  uint8_t slf[SLF_HDR_LEN + SLF_MAX_PAYLOAD];
  uint8_t wire[C1101_PKTLEN];
  uint8_t n = slf_build(slf, type, 0, src, seq, data, dlen);
  memset(wire, 0, C1101_PKTLEN);
  slf_wire_pack(wire, HUB_NODE_ID, HUB_NET_ID, slf, n);   // pads the rest to zero
  if (rx_tail < 16) memcpy(rxq[rx_tail++], wire, C1101_PKTLEN);
}

static char out[2048];
static void drain_out(void) {
  size_t n = hub::take((uint8_t*)out, sizeof out);
  out[n] = 0;
}
static int contains(const char* hay, const char* needle) { return strstr(hay, needle) != NULL; }

int main() {
  hub::begin();
  drain_out();
  CHECK(contains(out, "*** ShelfKit hub"));
  CHECK(contains(out, "radio ok"));

  // P -> PONG
  {
    const char* c = "P\n";
    hub::feed((const uint8_t*)c, 2); hub::loopStep(); drain_out();
    CHECK(contains(out, "PONG"));
  }

  // A tag POLL -> POLL_RSP on the air + "POLL src=0100" + "RSP 0100" log lines.
  {
    const uint8_t poll[8] = {5, 0, 1, 0xDC, 0x03, 0x00, 0x00, 0x00};  // up=5s att=1 hubrssi=-36
    int base = tx_n;
    push_rx(SLF_T_POLL, 0x0100, 0x07, poll, 8);
    hub::loopStep(); drain_out();
    CHECK(contains(out, "POLL src=0100"));
    CHECK(contains(out, "seq=07"));
    CHECK(contains(out, "RSP 0100 cmd=00"));
    // the reply is a POLL_RSP from the hub, addressed to the tag
    CHECK(tx_n == base + 1);
    uint8_t n = tx_log[base][0] + 2;
    uint16_t dst; uint8_t net; struct slf_frame f;
    CHECK(slf_wire_unpack(tx_log[base], n, &dst, &net, &f) == 1);
    CHECK(f.type == SLF_T_POLL_RSP && f.src == HUB_NODE_ID && f.seq == 0x07);
    CHECK(dst == 0x0100 && f.dlen == 3);
  }

  // Q -> pre-arm, then the tag's next poll is answered cmd=01 (stay awake).
  {
    const char* c = "Q0100\n";
    hub::feed((const uint8_t*)c, 6); hub::loopStep(); drain_out();
    CHECK(contains(out, "OK data"));
    int base = tx_n;
    const uint8_t poll[8] = {6, 0, 0, 0, 0, 0, 0, 0};
    push_rx(SLF_T_POLL, 0x0100, 0x08, poll, 8);
    hub::loopStep(); drain_out();
    CHECK(contains(out, "RSP 0100 cmd=01"));
    uint8_t n = tx_log[base][0] + 2;
    uint16_t dst; uint8_t net; struct slf_frame f;
    CHECK(slf_wire_unpack(tx_log[base], n, &dst, &net, &f) == 1);
    CHECK(f.data[0] == 1);   // SM_CMD_DATA
  }

  // S -> reliable DATA; a matching tag ACK turns it into "SENT 0100 ok att=1".
  {
    const char* c = "S00010102fc\n";   // dst=0100 payload=[01 02] chk=fc
    hub::feed((const uint8_t*)c, strlen(c));
    hub::loopStep(); drain_out();   // starts the send; no SENT yet (no ack)
    CHECK(!contains(out, "SENT"));
    // read the DATA frame the hub put on the air, take its seq
    CHECK(tx_n >= 1);
    uint8_t n = tx_log[tx_n - 1][0] + 2;
    uint16_t dst; uint8_t net; struct slf_frame f;
    CHECK(slf_wire_unpack(tx_log[tx_n - 1], n, &dst, &net, &f) == 1);
    CHECK(f.type == SLF_T_DATA && dst == 0x0100 && f.dlen == 2 && f.data[0] == 0x01 && f.data[1] == 0x02);
    g_ms += 5;
    push_rx(SLF_T_ACK, 0x0100, f.seq, 0, 0);   // the tag acknowledges
    hub::loopStep(); drain_out();
    CHECK(contains(out, "SENT 0100 ok att=1"));
  }

  // A bad checksum is rejected with ERR chk (no frame sent).
  {
    int base = tx_n;
    const char* c = "S00010102ff\n";   // wrong chk
    hub::feed((const uint8_t*)c, strlen(c)); hub::loopStep(); drain_out();
    CHECK(contains(out, "ERR chk"));
    CHECK(tx_n == base);
  }

  if (fails) { printf("hub: FAILED\n"); return 1; }
  printf("hub: OK\n");
  return 0;
}
