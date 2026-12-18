#include <Arduino.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ax_link.h"
#include "ax_pins.h"
#include "bootloader_image.h"
#include "tag_image.h"
#include "net_relay.h"

static uint8_t g_key[8] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};

// Staging buffer for bulk flash. Python fills it with short 'xfer' lines (no
// debug interaction), then 'commit' writes it all in ONE connect session so the
// chip is never left halted on the debug bus between blocks. 0xFC00 covers the
// whole flashable code space below the calibration page.
static uint8_t g_image[kCalibStart];
static uint32_t g_image_len = 0;

static int parse_u32(const char* s, uint32_t* out) {
  char* end = 0;
  unsigned long v;
  if (s == 0 || *s == 0) return 0;
  v = strtoul(s, &end, 16);
  if (end == s || *end != 0) return 0;
  *out = (uint32_t)v;
  return 1;
}

static void print_help(void) {
  Serial.println("AX8052 Flasher, ESP32-S3");
  Serial.println("pins");
  Serial.println("key <16 hex>       unlock key, LSB first. Default FFFFFFFFFFFFFFFF");
  Serial.println("setkey <16 hex>    write this key into the chip");
  Serial.println("unlock             one key, reports status bit 0x20");
  Serial.println("read <addr> <len>  read code, 128 bytes per chunk");
  Serial.println("write <addr> <hex> program words, even address, max 128 bytes, below FC00");
  Serial.println("xfer <off> <hex>   stage image bytes into the bulk buffer (no flash)");
  Serial.println("commit <addr>      write the staged image in one session, below FC00");
  Serial.println("flashboot          flash the built-in bootloader (no serial data)");
  Serial.println("flashtag           flash the built-in bootloader+tag image (no serial data)");
  Serial.println("erase              opcode 0x54 once, then poll for 0x01");
  Serial.println("pc                 read the program counter");
  Serial.println("pcon               read PCON (0x87): WDTRESET/SWRESET status of the last reset");
  Serial.println("pcr                post-mortem: halt the RUNNING core (no reset), pc + uart/timer sfrs");
  Serial.println("reset              CPU reset, stays halted");
  Serial.println("step               one instruction, then PC");
  Serial.println("steps <n>          reset, then n steps, hex 1..10");
  Serial.println("status             same as unlock");
  Serial.println("dump <addr> <len>  same as read");
  Serial.println("loop               DATA_IN follows DATA_OUT: high, low, then OE released");
  Serial.println("bits               96 clocks after status, buffer driving");
  Serial.println("bitsod             same, DATA_OUT high-Z");
  Serial.println("wire5 / wire6      one data wire, open drain");
  Serial.println("trace              CLK, DBG_EN, RESET_N, DATA during status");
  Serial.println("sense              read CLK, DATA, DBG_EN, RESET_N only");
  Serial.println("scan               read header pins only");
  Serial.println("uart               enter the bootloader, relay the console to UART0 (ESC -> app @115200)");
  Serial.println("bridge             transparent console<->UART0 @115200 (hub app), until reboot");
  Serial.println("app                cold-boot the app: BOOT high + reset (bootloader auto-runs), dump @115200");
  Serial.println("net                wifi/ws/ip status (the always-on hub-over-IP bridge)");
  Serial.println("config             current network settings (ssid/ws host+port/token/radio)");
  Serial.println("radio tag|cc1101   hub backend: tag = relay the AX8052 hub, cc1101 = this ESP is the hub");
  Serial.println("wifi ap | ap       drop to the config AP (web page to set creds)");
  Serial.println("device             reset the hub (comes back up in firmware)");
  Serial.println("boot               enter the hub's serial bootloader (hold BOOT through a reset)");
  Serial.println("reboot             reboot this ESP32");
  Serial.println("factory            wipe settings, reboot to the config AP");
  Serial.println("Do not power the AX8052 from 5 V.");
}

static void print_pins(void) {
  Serial.printf("CLK %d  DATA_OUT %d  DATA_IN %d  OE %d (active low)  RESET_N %d  DBG_EN %d\n",
                kPinClk, kPinDataOut, kPinDataIn, kPinOe, kPinResetN, kPinDbgEn);
}

static void print_bits(const uint8_t* bits, int n);

static int run_connect(ConnectSession* session) {
  ax_enter_debug();
  while (!session->ready() && !session->stopped()) {
    RunOps ran = ax_run(session->pending());
    if (!ran.ok) {
      Serial.printf("link: %s\n", ran.error ? ran.error : "fail");
      Serial.printf("replies %u\n", (unsigned)ran.replies.size());
      Serial.printf("sample bits %u\n", (unsigned)ran.sample_bits.size());
      if (!ran.sample_bits.empty()) print_bits(&ran.sample_bits[0], (int)ran.sample_bits.size());
      return 0;
    }
    session->on_replies(ran.replies);
  }
  if (session->stopped()) {
    Serial.printf("stop: %s\n", session->reason() ? session->reason() : "stopped");
    return 0;
  }
  return 1;
}

static void print_unlock(const ConnectSession& session) {
  Serial.printf("status %02X unlocked %d halt %d\n", session.last_status(),
                (session.last_status() & kStatusUnlocked) ? 1 : 0,
                (session.last_status() & kStatusHalt) ? 1 : 0);
}

// One caller key. Bit 0x20 clear refuses the access and does not claim success.
static int connect_for_access(ConnectSession* session, const char* what) {
  int ok = run_connect(session);
  if (session->have_status()) print_unlock(*session);
  if (!ok || (session->last_status() & kStatusUnlocked) == 0) {
    if (session->have_status() && (session->last_status() & kStatusUnlocked) == 0) {
      Serial.printf("locked: %s refused\n", what);
    }
    ax_leave_debug();
    return 0;
  }
  return 1;
}

static void print_bits(const uint8_t* bits, int n) {
  int i;
  int zeros = 0;
  for (i = 0; i < n; i++) {
    if (bits[i] == 0) zeros++;
    Serial.print(bits[i] ? '1' : '0');
  }
  Serial.println();
  Serial.printf("zeros %d of %d\n", zeros, n);
}

static void cmd_loop(void) {
  uint8_t level[3];
  ax_loopback(level);
  Serial.printf("loop high %u low %u release %u\n", level[0], level[1], level[2]);
}

static void cmd_sense(void) {
  AxSense sense;
  const char* name[4] = {"CLK", "DATA", "DBG_EN", "RESET_N"};
  int i;
  ax_sense_pins(&sense);
  for (i = 0; i < 4; i++) {
    Serial.printf("sense %s pd %u pu %u mv %d..%d\n", name[i], sense.pulldown[i], sense.pullup[i],
                  sense.mv_min[i], sense.mv_max[i]);
  }
  Serial.printf("sense DBG data pd %u pu %u\n", sense.data_dbg[0], sense.data_dbg[1]);
  Serial.printf("sense clock lows %d of 64\n", sense.clock_lows);
  Serial.printf("sense CLK drive high %u low %u\n", sense.clk_drive_high, sense.clk_drive_low);
}

static void cmd_scan(void) {
  AxScanPin pins[kScanPinCount];
  int i;
  ax_scan_pins(pins);
  for (i = 0; i < kScanPinCount; i++) {
    Serial.printf("scan %d pd %u pu %u mv %d..%d\n", pins[i].pin, pins[i].pulldown, pins[i].pullup,
                  pins[i].mv_min, pins[i].mv_max);
  }
}

// Enter the AX8052 bootloader: hold BOOT (PB3) LOW over a reset pulse and KEEP
// IT LOW afterwards. The bootloader runs first either way, but it only jumps to
// a valid app when BOOT reads HIGH in its main loop - so releasing BOOT high let
// a flashed app steal the reset and the banner never appeared.
static void ax_uart_boot_dance(void) {
  pinMode(kPinBoot, OUTPUT);
  pinMode(kPinResetN, OUTPUT);
  digitalWrite(kPinResetN, 1);  // reset released (idle)
  delay(50);
  digitalWrite(kPinBoot, 0);    // BOOT low -> force the bootloader
  delay(20);
  digitalWrite(kPinResetN, 0);  // assert reset
  delay(20);
  digitalWrite(kPinResetN, 1);  // release -> chip samples BOOT=low -> bootloader
  delay(20);
  // Keep BOOT driven low. Releasing it lets the AX8052's PB3 pull-up read high,
  // and the bootloader then auto-runs an already-installed app before '?' can
  // arrive. (cmd_run releases it later, after the app has been started.)
  digitalWrite(kPinBoot, 0);
  pinMode(kPinResetN, INPUT);
}

// Release the debug lines while idle: CLK (37), DATA_IN (33), RESET_N (34) and
// DBG_EN (38) must all be high-Z inputs, so they never drive the tag's nets.
static void ax_release_debug_bus(void) {
  pinMode(kPinClk, INPUT);
  pinMode(kPinDataOut, INPUT);
  pinMode(kPinDataIn, INPUT);
  pinMode(kPinOe, OUTPUT);
  digitalWrite(kPinOe, HIGH);  // buffer off (if fitted); a dangle if not
  pinMode(kPinDbgEn, INPUT);
  pinMode(kPinResetN, INPUT);
}

// Relay the PC console to the AX8052 bootloader over UART1 (PB4 TX / PB5 RX).
// The PC drives the bootloader protocol (? / K / hex / R) through this relay.
// ESC (0x1B) hands off to the running app's 115200 relay: after 'R' the app is
// at 115200 while this relay is still 38400, and a port reopen does not reset
// the ESP32 on this board, so a sentinel is the only way to switch it.
static void cmd_relay(void);   // forward: ESC switches to the 115200 relay

static void cmd_uart(void) {
  ax_release_debug_bus();
  Serial.println("uart: entering bootloader (BOOT low over reset), relaying UART0 at 38400");
  ax_uart_boot_dance();
  Serial1.begin(38400, SERIAL_8N1, kPinUartRxd, kPinUartTxd);
  Serial.println("uart: relaying @38400 (ESC switches to the app @115200)");
  for (;;) {
    // Drain both directions completely: the old one-byte-per-loop with a 1 ms
    // delay could forward only ~1 kB/s, so a 38400 hex upload overflowed the
    // USB CDC receive buffer and the bootloader saw dropped/merged characters.
    while (Serial.available()) {
      uint8_t c = (uint8_t)Serial.read();
      if (c == 0x1B) {             // ESC: the app is up, switch to its 115200
        Serial1.flush();           // let the 'R' just forwarded finish shifting
        Serial1.end();
        cmd_relay();               // does not return
      }
      Serial1.write(c);
    }
    while (Serial1.available()) Serial.write((uint8_t)Serial1.read());
    delay(0);
  }
}

// Reset the hub into the bootloader and run the flashed app via 'R'. The BOOT
// strap does not reliably reach the hub on this board, so 'R' is the way in. The
// ~6s OTA header check must finish before the command loop acts on 'R', hence the
// banner wait. The app keeps running after this returns; relay() talks to it.
static void cmd_run(void) {
  ax_release_debug_bus();
  pinMode(kPinBoot, OUTPUT);
  digitalWrite(kPinBoot, 0);       // bootloader
  pinMode(kPinResetN, OUTPUT);
  digitalWrite(kPinResetN, 1);
  digitalWrite(kPinResetN, 0);     // reset into the bootloader
  delay(20);
  digitalWrite(kPinResetN, 1);
  Serial1.begin(38400, SERIAL_8N1, kPinUartRxd, kPinUartTxd);
  // Wait for the banner, not a single 'r': the OTA check prints "OTA hdr " (which
  // contains 'r') before the command loop exists, so an 'r' match sent 'R' before
  // the bootloader could read it.
  static const char banner[] = "Bootloader";
  uint8_t matched = 0;
  uint32_t t0 = millis();
  while (matched < sizeof banner - 1 && (millis() - t0) < 9000) {
    while (Serial1.available()) {
      char c = (char)Serial1.read();
      if (c == banner[matched]) {
        if (++matched == sizeof banner - 1)
          break;
      } else {
        matched = (c == banner[0]) ? 1 : 0;
      }
    }
    delay(1);
  }
  Serial1.write('R');               // run the flashed application
  // Read the bootloader's answer at 38400 and show it: "OK-Running Application",
  // or "ERR-no Application" when the jump vector is unset (the image was flashed
  // without its 0x0000 reset jump). The app then re-inits the UART at 115200, so
  // stop at that line and let relay() take over.
  {
    char line[24];
    uint8_t n = 0;
    uint32_t t = millis();
    while ((millis() - t) < 1500) {
      if (!Serial1.available()) { delay(1); continue; }
      char c = (char)Serial1.read();
      if (c == '\r') continue;
      if (c == '\n') {
        line[n] = 0;
        if (n) {
          Serial.print("run: bootloader said ");
          Serial.println(line);
        }
        n = 0;
        if (strstr(line, "OK-Running") || strstr(line, "ERR-no")) break;
        continue;
      }
      if (n < sizeof line - 1) line[n++] = c;
    }
  }
  // Release BOOT now, not after the forwarding window: the app's init and its
  // radio bring-up must run with PB3 in its normal (pulled-up) state, exactly
  // as on a cold boot. Held low, the ESP32 fights the NFC/BOOT net on the real
  // PCB through the whole radio init.
  pinMode(kPinBoot, INPUT_PULLUP);
  pinMode(kPinResetN, INPUT);
  Serial1.end();
  // Forward the app's own boot output at its 115200: the banner (with the fw
  // version) and then "radio ok, ... listening" or "radio init failed, err=N".
  // Losing these to the baud switch is why a wedged or radio-less hub looked
  // like a silent port. relay() re-begins fresh and takes over afterwards.
  Serial1.begin(115200, SERIAL_8N1, kPinUartRxd, kPinUartTxd);
  {
    uint32_t t = millis();
    while ((millis() - t) < 1500) {
      while (Serial1.available()) Serial.write((uint8_t)Serial1.read());
      delay(1);
    }
  }
  Serial1.end();
  Serial.println("run: app started, send relay to talk to it");
}

// Fresh 115200 relay of the (already running) hub app. Releases BOOT/RESET so a
// later reset (e.g. the ESP32 rebooting) comes up in the app, not the bootloader.
static void cmd_relay(void) {
  ax_release_debug_bus();
  pinMode(kPinBoot, INPUT_PULLUP);    // BOOT high: a reset must run the app
  pinMode(kPinResetN, INPUT);  // RESET_N high: not held in reset
  Serial1.begin(115200, SERIAL_8N1, kPinUartRxd, kPinUartTxd);
  while (Serial.available()) Serial.read();
  Serial.println("bridge: transparent console<->UART0 @115200; reboot the ESP32 to leave");
  Serial.flush();
  for (;;) {
    while (Serial.available()) Serial1.write((uint8_t)Serial.read());
    while (Serial1.available()) Serial.write((uint8_t)Serial1.read());
    delay(0);
  }
}

// One-shot for the server: start the app, then relay it.
static void cmd_bridge(void) {
  cmd_run();
  cmd_relay();
}

// Decisive diagnostic: reset into the bootloader, run the app via 'R', switch
// to 115200 immediately (no settle gap, so we catch the boot banner), then dump
// the app's raw output as printable + a byte count, and hex-dump the P and V
// replies. Tells us whether the app is up, at what baud, and whether it answers.
static void dump_stream(uint32_t ms, const char* label) {
  uint32_t t1 = millis();
  int cnt = 0;
  Serial.print(label);
  while (millis() - t1 < ms) {
    while (Serial1.available()) {
      int c = Serial1.read();
      Serial.write(c >= 32 && c < 127 ? (char)c : '.');
      cnt++;
    }
    delay(1);
  }
  Serial.printf("\n  %s: %d bytes\n", label, cnt);
}

static void hex_reply(uint32_t ms, const char* label) {
  uint32_t t1 = millis();
  int cnt = 0;
  Serial.printf("  %s:", label);
  while (millis() - t1 < ms) {
    while (Serial1.available()) {
      int c = Serial1.read();
      Serial.printf(" %02X", (unsigned)c);
      cnt++;
    }
    delay(1);
  }
  Serial.printf("  (%d bytes)\n", cnt);
}

static void cmd_diag(void) {
  ax_release_debug_bus();
  ax_uart_boot_dance();          // proven dance: reset-settle, BOOT low -> bootloader
  Serial1.begin(38400, SERIAL_8N1, kPinUartRxd, kPinUartTxd);
  Serial.println("diag: [A] boot, no input (3s):");
  dump_stream(3000, "A");
  Serial1.write('?');
  Serial1.flush();
  dump_stream(1500, "B?");
  Serial1.write('R');
  Serial1.flush();
  // Release BOOT right after R so the app's radio bring-up runs with PB3 in its
  // normal state, as on a cold boot; held low, the ESP32 fights the NFC/BOOT net
  // for the whole init.
  pinMode(kPinBoot, INPUT_PULLUP);
  pinMode(kPinResetN, INPUT);
  Serial1.end();
  // Switch to the app's 115200 at once, so its boot banner and "radio ok" (or
  // "radio init failed") are captured instead of lost during the baud change.
  Serial1.begin(115200, SERIAL_8N1, kPinUartRxd, kPinUartTxd);
  Serial.println("diag: [C] app @115200 raw (4s):");
  hex_reply(4000, "C");
  Serial1.write("V\n");               // the hub only acts on a whole line
  Serial1.flush();
  Serial.println("diag: [D] after V newline (2s):");
  dump_stream(2000, "D");
  Serial1.write("P\n");
  Serial1.flush();
  Serial.println("diag: [E] after P newline (2s):");
  dump_stream(2000, "E");
  Serial1.end();
  pinMode(kPinBoot, INPUT_PULLUP);
  pinMode(kPinResetN, INPUT);
  Serial.println("diag: done");
}

// Cold-boot equivalent: BOOT released HIGH, pulse RESET, so the AX8052's own
// bootloader auto-runs the flashed app - exactly what a power-up does (and what
// the working tags do). Contrast with cmd_run, where 'R' starts the app with
// BOOT held low; if only the cold path works, the BOOT/PB3 level during init is
// the culprit.
static void cmd_app(void) {
  ax_release_debug_bus();
  pinMode(kPinBoot, INPUT_PULLUP);      // BOOT high: the bootloader runs the app
  pinMode(kPinResetN, OUTPUT);
  digitalWrite(kPinResetN, 1);
  digitalWrite(kPinResetN, 0);          // reset with BOOT high
  delay(20);
  digitalWrite(kPinResetN, 1);
  pinMode(kPinResetN, INPUT);
  Serial1.begin(115200, SERIAL_8N1, kPinUartRxd, kPinUartTxd);
  {
    uint32_t guard[] = {4000, 1500, 1500};
    const char* tag[] = {"app: [A] boot @115200 (4s):", "app: [B] after V (1.5s):",
                         "app: [C] after P (1.5s):"};
    for (int i = 0; i < 3; i++) {
      Serial.println();
      Serial.println(tag[i]);
      uint32_t t = millis();
      while ((millis() - t) < guard[i]) {
        while (Serial1.available()) Serial.write((uint8_t)Serial1.read());
        delay(1);
      }
      if (i == 0) { Serial1.write("V\n"); Serial1.flush(); }
      if (i == 1) { Serial1.write("P\n"); Serial1.flush(); }
    }
  }
  Serial1.end();
  Serial.println("\napp: done");
}

static void cmd_wire(int pin) {
  uint8_t self[2];
  uint8_t fall[96];
  uint8_t late[96];
  uint8_t high[96];
  uint8_t high_spin[96];
  uint8_t low_spin[96];
  ax_wire_self(pin, self);
  ax_wire_capture(pin, fall, 96, late, high, high_spin, low_spin);
  Serial.printf("wire %d self_low %u self_high %u\n", pin, self[0], self[1]);
  Serial.println("fall");
  print_bits(fall, 96);
  Serial.println("late");
  print_bits(late, 96);
  Serial.println("high");
  print_bits(high, 96);
  Serial.println("highspin");
  print_bits(high_spin, 96);
  Serial.println("lowspin");
  print_bits(low_spin, 96);
}

static void cmd_bits(int open_drain) {
  uint8_t bits[96];
  int n = ax_capture(bits, 96, open_drain);
  if (n < 0) {
    Serial.println("capture setup failed");
    return;
  }
  Serial.println(open_drain ? "bitsod" : "bits");
  print_bits(bits, n);
}

static void cmd_erase(void) {
  ConnectSession session(g_key);
  std::vector<Op> ops;
  RunOps ran;
  int linked = run_connect(&session);

  // A framing error has no status byte: do not clock 0x54. A decoded status
  // with bit 0x20 clear still gets one opcode. Secure erase does not need the key.
  if (!linked && (!session.have_status() || !session.stopped())) {
    ax_leave_debug();
    return;
  }
  append_bulk_erase(&ops);
  ran = ax_run(ops);
  if (!ran.ok || !take_bulk_erase(ran.replies.empty() ? 0 : &ran.replies[0],
                                  (int)ran.replies.size())) {
    Serial.println(ran.error ? ran.error : "erase reply");
    ax_leave_debug();
    return;
  }
  Serial.println("tx 54");
  Serial.flush();
  {
    uint8_t polled = 0;
    int got = ax_poll_frame(1600000, &polled);
    std::vector<Op> status_ops;
    if (got) Serial.printf("poll %02X\n", polled);
    else Serial.println("poll none");
    append_status(&status_ops);
    ran = ax_run(status_ops);
    if (erase_completed(got, polled)) Serial.println("erase done");
    else Serial.println("erase incomplete");
    if (ran.ok && ran.replies.size() == 1) {
      // The erase clears the key. This session does not report the port unlocked.
      Serial.printf("status %02X\n", ran.replies[0]);
    } else {
      Serial.println(ran.error ? ran.error : "status after erase");
    }
  }
  ax_leave_debug();
}

static void cmd_status(void) {
  ConnectSession session(g_key);
  run_connect(&session);
  if (session.have_status()) print_unlock(session);
  ax_leave_debug();
}

static void cmd_trace(void) {
  AxTrace trace;
  ConnectSession session(g_key);
  memset(&trace, 0, sizeof(trace));
  ax_trace_bind(&trace);
  run_connect(&session);
  ax_clock_listen(4096);
  ax_trace_bind(0);
  Serial.printf("trace DBG_EN %u\n", trace.dbg_en);
  Serial.printf("trace RESET low %u high %u\n", trace.reset_low, trace.reset_high);
  Serial.printf("trace DATA at_dbg %u at_reset_low %u at_reset_high %u\n", trace.data_dbg,
                trace.data_reset_low, trace.data_reset_high);
  Serial.printf("trace CLK high %u low %u edges %u\n", (unsigned)trace.clk_high,
                (unsigned)trace.clk_low, (unsigned)trace.edges);
  Serial.printf("trace DATA lows %u of %u\n", (unsigned)trace.data_low, (unsigned)trace.data_reads);
  Serial.printf("trace listen lows %u of %u\n", (unsigned)trace.listen_low,
                (unsigned)trace.listen_clocks);
  if (session.ready()) {
    Serial.printf("status %02X unlocked %d halt %d\n", session.last_status(),
                  (session.last_status() & kStatusUnlocked) ? 1 : 0,
                  (session.last_status() & kStatusHalt) ? 1 : 0);
  }
  ax_leave_debug();
}

// A desynced chunk is recovered on the wire: re-enter debug and re-unlock, then
// redo the chunk. The host re-sending the whole command used to race the ESP32's
// 288-byte input buffer (line too long) and lose the link; doing the re-sync
// here keeps exactly one command in flight at a time.
static const int kMaxChunkRetries = 8;

static int resync_link(const char* what) {
  ConnectSession session(g_key);
  return connect_for_access(&session, what);
}

static void cmd_read(uint16_t addr, uint32_t len) {
  RunOps ran;
  uint32_t i;

  if (len == 0 || (uint32_t)addr + len > 0x10000u) {
    Serial.println("range exceeds code space");
    return;
  }

  ConnectSession session(g_key);
  if (!connect_for_access(&session, "read")) return;

  std::vector<Op> cfg;
  append_code_config(&cfg);
  ran = ax_run(cfg);
  if (!ran.ok || ran.replies.size() != 1 || ran.replies[0] != kAck) {
    Serial.println("code config ack");
    ax_leave_debug();
    return;
  }

  for (i = 0; i < len;) {
    uint32_t n = len - i;
    if (n > kTransferChunk) n = kTransferChunk;
    int attempt = 0;
    int ok = 0;
    std::vector<uint8_t> bytes;
    const char* err = 0;
    while (attempt < kMaxChunkRetries && !ok) {
      attempt++;
      uint32_t j;
      std::vector<Op> chunk;
      bytes.clear();
      for (j = 0; j < n; j++) append_code_byte(&chunk, (uint16_t)(addr + i + j));
      RunOps dumped = ax_run(chunk);
      if (dumped.ok && collect_dump_bytes(dumped.replies.empty() ? 0 : &dumped.replies[0],
                                          (int)dumped.replies.size(), n, &bytes, &err)) {
        ok = 1;
        break;
      }
      if (attempt >= kMaxChunkRetries) {
        Serial.printf("read: %s\n", dumped.error ? dumped.error : (err ? err : "fail"));
        break;
      }
      if (!resync_link("read")) {
        Serial.println("read: re-sync lost");
        break;
      }
      delay(1 + (attempt < 4 ? attempt : 4));
    }
    if (!ok) {
      ax_leave_debug();
      return;
    }
    for (uint32_t j = 0; j < bytes.size(); j++) {
      if ((j % 16u) == 0) Serial.printf("%04X:", (unsigned)(addr + i + j));
      Serial.printf(" %02X", bytes[j]);
      if ((j % 16u) == 15u || j + 1 == bytes.size()) Serial.println();
    }
    i += n;
  }
  ax_leave_debug();
}

static int hex_nibble(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

static int parse_hex_bytes(const char* text, uint8_t* out, int cap, int* nout) {
  int n = 0;
  if (text == 0 || out == 0 || nout == 0) return 0;
  while (text[0] != 0) {
    int hi;
    int lo;
    if (text[1] == 0) return 0;
    hi = hex_nibble(text[0]);
    lo = hex_nibble(text[1]);
    if (hi < 0 || lo < 0) return 0;
    if (n >= cap) return 0;
    out[n++] = (uint8_t)((hi << 4) | lo);
    text += 2;
  }
  *nout = n;
  return n > 0;
}

static void cmd_write(uint16_t addr, const uint8_t* data, uint32_t len) {
  uint32_t off;
  if ((addr & 1u) || (len & 1u) || len == 0) {
    Serial.println("write needs an even address and an even length");
    return;
  }
  if ((uint32_t)addr + len > kCalibStart) {
    Serial.println("calibration page");
    return;
  }
  unsigned long t_cmd = millis();
  uint32_t bb_us = 0;
  ConnectSession session(g_key);
  if (!connect_for_access(&session, "write")) return;
  for (off = 0; off < len;) {
    uint32_t n = len - off;
    if (n > kTransferChunk) n = kTransferChunk;
    int attempt = 0;
    int ok = 0;
    unsigned long t_blk = millis();
    while (attempt < kMaxChunkRetries && !ok) {
      attempt++;
      ok = 1;
      // Split each 128-byte chunk into two sub-writes so every wire line stays
      // short (~139 hex chars). A 267-char one-shot line overflowed the command
      // buffer ("line too long") and dropped the whole write; two short lines
      // leave a large margin against a desynced/stray-byte line.
      for (uint32_t h = 0; h < n && ok;) {
        uint32_t hn = n - h;
        if (hn > (kTransferChunk / 2)) hn = kTransferChunk / 2;
        std::vector<Op> ops;
        RunOps ran;
        const char* err = 0;
        if (!append_code_bytes(&ops, (uint16_t)(addr + off + h), data + off + h, hn)) {
          Serial.println("write range");
          ax_leave_debug();
          return;
        }
        unsigned long t_run = millis();
        uint32_t t_bb = (uint32_t)micros();
        if (!ops.empty()) {
          ran = ax_run(ops);
          if (!(ran.ok && take_code_bytes(ran.replies.empty() ? 0 : &ran.replies[0],
                                           (int)ran.replies.size(), data + off + h, hn, &err))) {
            ok = 0;
            break;
          }
        }
        bb_us += (uint32_t)micros() - t_bb;
        // Catch a slow sub-write even when the firmware succeeds on its first
        // attempt (no 'wr retry' line): the 42s block hides inside ax_run or its
        // internal retries, which Python never sees.
        if (millis() - t_run > 2000) {
          Serial.printf("  slow sub %04X a%d %lums\n", (unsigned)(addr + off + h), attempt,
                        (unsigned long)(millis() - t_run));
        }
        h += hn;
      }
      if (ok) break;
      if (attempt >= kMaxChunkRetries) {
        Serial.printf("write fail at %04X after %d tries\n", (unsigned)(addr + off), attempt);
        break;
      }
      // A retry means the bit-bang append or its readback failed; log the exact
      // address and which half (h) so a slow/stuck block can be pinned down.
      unsigned long t_pre = millis();
      Serial.printf("wr retry %04X a%d\n", (unsigned)(addr + off), attempt);
      if (!resync_link("write")) {
        Serial.printf("write fail at %04X: re-sync lost\n", (unsigned)(addr + off));
        break;
      }
      Serial.printf("  %04X resync=%lums\n", (unsigned)(addr + off),
                    (unsigned long)(millis() - t_pre));
      delay(5 + (attempt < 4 ? attempt : 4));
    }
    if (millis() - t_blk > 2000) {
      Serial.printf("  blk %04X total=%lums a=%d\n", (unsigned)(addr + off),
                    (unsigned long)(millis() - t_blk), attempt);
    }
    if (!ok) {
      ax_leave_debug();
      return;
    }
    off += n;
    yield();   /* keep the ESP32 loopTask watchdog fed during a bulk write */
  }
  // t= is the firmware's own elapsed time for this block. The host compares it
  // to its wall clock: if the host waits 40s but t~1s, the stall is the USB-CDC
  // path, not the flash/bit-bang. bb= is the time spent inside ax_run (the
  // bit-bang itself); t-bb is schedule building and reply checking.
  Serial.printf("write ok %04X %u t=%lu bb=%lu\n", addr, (unsigned)len,
                (unsigned long)(millis() - t_cmd), (unsigned long)(bb_us / 1000u));
  ax_leave_debug();
}

// Stage image bytes into g_image. No debug interaction -- the chip is untouched
// here, so these lines are fast and safe to send back-to-back. off is relative
// to the start of the image (the base address is supplied to commit).
static void cmd_xfer(uint32_t off, const char* hex) {
  int n = 0;
  if (off >= kCalibStart ||
      !parse_hex_bytes(hex, g_image + off, (int)(kCalibStart - off), &n)) {
    Serial.println("xfer range");
    return;
  }
  if (off + n > g_image_len) g_image_len = off + n;
  Serial.printf("xfer ok %X %u\n", (unsigned)off, (unsigned)n);
}

// Write the staged image at addr in one connect session. Reuses cmd_write, which
// connects once and writes every chunk in that session (FF words emit nothing).
static void cmd_commit(uint16_t addr) {
  if (g_image_len == 0) {
    Serial.println("nothing staged, xfer first");
    return;
  }
  if ((addr & 1u) || (uint32_t)addr + g_image_len > kCalibStart) {
    Serial.println("commit needs an even address below FC00");
    return;
  }
  ax_report_clock();   // the half-period actually in use for this write
  cmd_write(addr, g_image, g_image_len);
  g_image_len = 0;
}

// Flash the embedded bootloader with no serial data transfer: stage the built-in
// array, then commit it in one session. The host still does erase + unlock first.
static void cmd_flashboot(void) {
  if (g_bootloader_image_len == 0 ||
      (uint32_t)g_bootloader_image_addr + g_bootloader_image_len > kCalibStart) {
    Serial.println("bad embedded bootloader");
    return;
  }
  memcpy(g_image, g_bootloader_image, g_bootloader_image_len);
  g_image_len = g_bootloader_image_len;
  Serial.printf("flashboot %u bytes @ %04X\n", (unsigned)g_bootloader_image_len,
                (unsigned)g_bootloader_image_addr);
  cmd_commit(g_bootloader_image_addr);
}

// Flash the embedded bootloader+tag image (vusion-full) with no serial data: the
// same one-session staged commit as flashboot, but with the bootloader and the
// tag application already merged and the 0xD7FE jump vector installed. For a
// blank tag this is the single flash operation that lays down everything.
static void cmd_flashtag(void) {
  if (g_tag_image_len == 0 ||
      (uint32_t)g_tag_image_addr + g_tag_image_len > kCalibStart) {
    Serial.println("bad embedded tag image");
    return;
  }
  memcpy(g_image, g_tag_image, g_tag_image_len);
  g_image_len = g_tag_image_len;
  Serial.printf("flashtag %u bytes @ %04X\n", (unsigned)g_tag_image_len,
                (unsigned)g_tag_image_addr);
  cmd_commit(g_tag_image_addr);
}

static int run_acked(const std::vector<Op>& ops) {
  RunOps ran = ax_run(ops);
  if (!ran.ok || !take_ack(ran.replies.empty() ? 0 : &ran.replies[0], (int)ran.replies.size())) {
    Serial.println(ran.error ? ran.error : "ack");
    return 0;
  }
  return 1;
}

static int print_pc(void) {
  std::vector<Op> ops;
  RunOps ran;
  uint16_t pc = 0;
  append_read_pc(&ops);
  ran = ax_run(ops);
  if (!ran.ok || !take_pc(ran.replies.empty() ? 0 : &ran.replies[0], (int)ran.replies.size(), &pc)) {
    Serial.println(ran.error ? ran.error : "pc reply");
    return 0;
  }
  Serial.printf("pc %04X\n", pc);
  return 1;
}

static void cmd_pc(void) {
  ConnectSession session(g_key);
  if (!connect_for_access(&session, "pc")) return;
  print_pc();
  ax_leave_debug();
}

// Read PCON (0x87) while the core is halted: one injected MOV WBTEST,PCON
// (85 87 8F) stages it into the WBTEST SFR the link already reports, so the
// exec reply carries the live value. Diagnostic: bit 5 WDTRESET vs bit 0..3
// status tells which reset is driving a boot loop. Halts the running app, so it
// reads the register at the instant of halt.
// (0xA8 is IE on this part - an earlier revision read it here by mistake.)
static void cmd_pcon(void) {
  ConnectSession session(g_key);
  if (!connect_for_access(&session, "pcon")) return;
  const uint8_t insn[3] = {0x85, 0x87, 0x8F};
  std::vector<Op> ops;
  append_exec(&ops, insn, 3);
  RunOps ran = ax_run(ops);
  if (!ran.ok || ran.replies.size() < 2) {
    Serial.println(ran.error ? ran.error : "pcon reply");
    ax_leave_debug();
    return;
  }
  Serial.printf("pcon %02X\n", ran.replies[0]);
  ax_leave_debug();
}

// Post-mortem: attach WITHOUT the reset pulse, halt the running core, and read
// the PC plus the UART, baud-timer, clock and stack SFRs. For an app wedged
// with its serial line dead this is the only way to ask where it is stuck:
// a PC inside log_putc means the transmitter never empties (T0* shows why),
// a PC anywhere else says which loop owns the core. T0CNT is read twice; a
// change between the two reads means the baud clock is still ticking.
static void cmd_pcr(void) {
  struct Sfr {
    const char* name;
    uint8_t addr;
  };
  static const Sfr sfrs[] = {
      {"SP", 0x81},       {"PCON", 0x87},      {"IE", 0xA8},        {"CLKCON", 0xC6},
      {"U0CTRL", 0xE4},   {"U0STATUS", 0xE5},  {"U0SHREG", 0xE6},   {"U0MODE", 0xE7},
      {"T0CLKSRC", 0x9A}, {"T0MODE", 0x99},    {"T0PERIOD0", 0x9E}, {"T0PERIOD1", 0x9F},
      {"T0CNT0", 0x9C},   {"T0CNT1", 0x9D},   {"T0STATUS", 0x9B},
      {"T0CNT0b", 0x9C},  {"T0CNT1b", 0x9D},
      /* Port pins: PINx = live input level, PORTx = output latch, DIRx = direction.
       * Lets a panel bring-up see PA5 (supply), PB2 (EPD BUSY) and PB5 (EPD RST)
       * without a scope. */
      {"PORTA", 0x80},    {"PORTB", 0x88},    {"PORTC", 0x90},
      {"PINA", 0xC8},     {"PINB", 0xE8},     {"PINC", 0xF8},
      {"DIRA", 0x89},     {"DIRB", 0x8A},     {"DIRC", 0x8B},
  };
  const int count = (int)(sizeof sfrs / sizeof sfrs[0]);
  ax_enter_debug_noreset();
  ConnectSession session(g_key);
  if (!connect_for_access(&session, "pcr")) {
    ax_leave_debug();
    return;
  }
  print_pc();
  std::vector<Op> ops;
  for (int i = 0; i < count; i++) {
    const uint8_t insn[3] = {0x85, sfrs[i].addr, 0x8F};   // MOV WBTEST,<sfr>
    append_exec(&ops, insn, 3);
  }
  RunOps ran = ax_run(ops);
  if (!ran.ok) {
    Serial.println(ran.error ? ran.error : "pcr replies");
    ax_leave_debug();
    return;
  }
  if ((int)ran.replies.size() < 2 * count)
    Serial.printf("pcr: short reply (%u of %d)\n", (unsigned)ran.replies.size(), 2 * count);
  for (int i = 0; i < count && 2 * i < (int)ran.replies.size(); i++)
    Serial.printf("pcr %-9s %02X\n", sfrs[i].name, ran.replies[2 * i]);
  Serial.println("pcr: core left halted; 'run' or 'bridge' restarts it");
  ax_leave_debug();
}

static void cmd_reset(void) {
  std::vector<Op> ops;
  ConnectSession session(g_key);
  if (!connect_for_access(&session, "reset")) return;
  append_simple(&ops, 0x59);
  if (!run_acked(ops)) {
    ax_leave_debug();
    return;
  }
  ops.clear();
  append_simple(&ops, 0x5A);
  if (!run_acked(ops)) {
    ax_leave_debug();
    return;
  }
  print_pc();
  ax_leave_debug();
}

static void cmd_steps(uint32_t n) {
  uint32_t i;
  std::vector<Op> ops;
  ConnectSession session(g_key);
  if (n == 0 || n > 16) {
    Serial.println("steps 1..16");
    return;
  }
  if (!connect_for_access(&session, "steps")) return;
  append_simple(&ops, 0x59);
  if (!run_acked(ops)) {
    ax_leave_debug();
    return;
  }
  ops.clear();
  append_simple(&ops, 0x5A);
  if (!run_acked(ops)) {
    ax_leave_debug();
    return;
  }
  if (!print_pc()) {
    ax_leave_debug();
    return;
  }
  for (i = 0; i < n; i++) {
    ops.clear();
    append_simple(&ops, 0x58);
    if (!run_acked(ops) || !print_pc()) {
      ax_leave_debug();
      return;
    }
  }
  ax_leave_debug();
}

static void cmd_step(void) {
  std::vector<Op> ops;
  ConnectSession session(g_key);
  if (!connect_for_access(&session, "step")) return;
  append_simple(&ops, 0x58);
  if (!run_acked(ops)) {
    ax_leave_debug();
    return;
  }
  print_pc();
  ax_leave_debug();
}

static void cmd_setkey(const uint8_t key[8]) {
  std::vector<Op> ops;
  RunOps ran;
  const char* err = 0;
  size_t r;
  ConnectSession session(g_key);
  if (!connect_for_access(&session, "setkey")) return;
  if (!append_set_key(&ops, key)) {
    Serial.println("setkey range");
    ax_leave_debug();
    return;
  }
  ran = ax_run(ops);
  if (!ran.ok || !take_set_key(ran.replies.empty() ? 0 : &ran.replies[0],
                               (int)ran.replies.size(), &err)) {
    Serial.println(err ? err : (ran.error ? ran.error : "setkey reply"));
    for (r = 0; r < ran.replies.size() && r < 16; r++) Serial.printf(" %02X", ran.replies[r]);
    if (!ran.replies.empty()) Serial.println();
    ax_leave_debug();
    return;
  }
  memcpy(g_key, key, 8);
  Serial.printf("setkey ok %02X%02X%02X%02X%02X%02X%02X%02X\n", key[7], key[6], key[5], key[4],
                key[3], key[2], key[1], key[0]);
  ax_leave_debug();
}

static void handle_line(char* line) {
  char* cmd;
  char* arg1;
  char* arg2;
  uint32_t a = 0;
  uint32_t b = 0;

  while (*line == ' ' || *line == '\t') line++;
  if (*line == 0) return;
  cmd = line;
  arg1 = 0;
  arg2 = 0;
  while (*line && *line != ' ' && *line != '\t') line++;
  if (*line) {
    *line++ = 0;
    while (*line == ' ' || *line == '\t') line++;
    if (*line) arg1 = line;
  }
  if (arg1) {
    line = arg1;
    while (*line && *line != ' ' && *line != '\t') line++;
    if (*line) {
      *line++ = 0;
      while (*line == ' ' || *line == '\t') line++;
      if (*line) arg2 = line;
    }
  }
  if (arg2) {
    line = arg2;
    while (*line && *line != ' ' && *line != '\t') line++;
    *line = 0;
  }

  // Network / hub-over-IP bridge commands (see net_relay.cpp). Recognized ones
  // are handled and return; anything else falls through to the flasher commands.
  if (net_handle(cmd, arg1)) return;

  if (strcmp(cmd, "help") == 0) {
    print_help();
    return;
  }
  if (strcmp(cmd, "pins") == 0) {
    print_pins();
    return;
  }
  if (strcmp(cmd, "key") == 0) {
    if (!parse_key_hex(arg1, g_key)) {
      Serial.println("key needs 16 hex digits");
      return;
    }
    Serial.println("key ok");
    return;
  }
  if (strcmp(cmd, "setkey") == 0) {
    uint8_t key[8];
    if (!parse_key_hex(arg1, key)) {
      Serial.println("setkey needs 16 hex digits");
      return;
    }
    cmd_setkey(key);
    return;
  }
  if (strcmp(cmd, "unlock") == 0 || strcmp(cmd, "status") == 0) {
    cmd_status();
    return;
  }
  if (strcmp(cmd, "read") == 0 || strcmp(cmd, "dump") == 0) {
    if (arg1 == 0 || arg2 == 0 || !parse_u32(arg1, &a) || !parse_u32(arg2, &b) || a > 0xFFFF) {
      Serial.println("read <addr> <len>");
      return;
    }
    cmd_read((uint16_t)a, b);
    return;
  }
  if (strcmp(cmd, "write") == 0) {
    uint8_t data[kTransferChunk];
    int n = 0;
    if (arg1 == 0 || arg2 == 0 || !parse_u32(arg1, &a) || a > 0xFFFF ||
        !parse_hex_bytes(arg2, data, (int)kTransferChunk, &n)) {
      Serial.println("write <addr> <hexbytes>");
      return;
    }
    cmd_write((uint16_t)a, data, (uint32_t)n);
    return;
  }
  if (strcmp(cmd, "xfer") == 0) {
    if (arg1 == 0 || arg2 == 0 || !parse_u32(arg1, &a)) {
      Serial.println("xfer <off> <hexbytes>");
      return;
    }
    cmd_xfer(a, arg2);
    return;
  }
  if (strcmp(cmd, "commit") == 0) {
    if (arg1 == 0 || !parse_u32(arg1, &a) || a > 0xFFFF) {
      Serial.println("commit <addr>");
      return;
    }
    cmd_commit((uint16_t)a);
    return;
  }
  if (strcmp(cmd, "flashboot") == 0) {
    cmd_flashboot();
    return;
  }
  if (strcmp(cmd, "flashtag") == 0) {
    cmd_flashtag();
    return;
  }
  if (strcmp(cmd, "trace") == 0) {
    cmd_trace();
    return;
  }
  if (strcmp(cmd, "erase") == 0) {
    cmd_erase();
    return;
  }
  if (strcmp(cmd, "pc") == 0) {
    cmd_pc();
    return;
  }
  if (strcmp(cmd, "pcon") == 0) {
    cmd_pcon();
    return;
  }
  if (strcmp(cmd, "pcr") == 0) {
    cmd_pcr();
    return;
  }
  if (strcmp(cmd, "reset") == 0) {
    cmd_reset();
    return;
  }
  if (strcmp(cmd, "step") == 0) {
    cmd_step();
    return;
  }
  if (strcmp(cmd, "steps") == 0) {
    if (arg1 == 0 || !parse_u32(arg1, &a) || a > 16) {
      Serial.println("steps 1..16");
      return;
    }
    cmd_steps(a);
    return;
  }
  if (strcmp(cmd, "loop") == 0) {
    cmd_loop();
    return;
  }
  if (strcmp(cmd, "bits") == 0) {
    cmd_bits(0);
    return;
  }
  if (strcmp(cmd, "bitsod") == 0) {
    cmd_bits(1);
    return;
  }
  if (strcmp(cmd, "wire5") == 0) {
    cmd_wire(kPinDataOut);
    return;
  }
  if (strcmp(cmd, "wire6") == 0) {
    cmd_wire(kPinDataIn);
    return;
  }
  if (strcmp(cmd, "sense") == 0) {
    cmd_sense();
    return;
  }
  if (strcmp(cmd, "scan") == 0) {
    cmd_scan();
    return;
  }
  if (strcmp(cmd, "uart") == 0) {
    cmd_uart();
    return;
  }
  if (strcmp(cmd, "bridge") == 0) {
    cmd_bridge();
    return;
  }
  if (strcmp(cmd, "run") == 0) {
    cmd_run();
    return;
  }
  if (strcmp(cmd, "relay") == 0) {
    cmd_relay();
    return;
  }
  if (strcmp(cmd, "diag") == 0) {
    cmd_diag();
    return;
  }
  if (strcmp(cmd, "app") == 0) {
    cmd_app();
    return;
  }
  Serial.println("unknown, help");
}

void setup(void) {
  Serial.begin(115200);
  ax_pins_begin();
  // Straight to high-Z idle: from power-on the debug lines must not drive the
  // tag's LED/debug nets until a command actually needs them.
  ax_release_debug_bus();
  delay(200);
  Serial.printf("AX8052 Flasher build 20261217-hiz-idle (clock %d ns/half, %d kHz)\n",
                kClockHalfNs, 500000 / kClockHalfNs);
  Serial.printf("esp32 md5=%s (OTA build)\n", ESP.getSketchMD5().c_str());
  ax_report_clock();
  print_help();
  print_pins();
  net_init();
}

void loop(void) {
  static char buf[512];
  static int n = 0;
  static int overflow = 0;
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      buf[n] = 0;
      if (overflow) {
        Serial.println("line too long");
        overflow = 0;
        n = 0;
        continue;
      }
      n = 0;
      handle_line(buf);
      // Idle high-Z: never leave the debug lines driving the tag between
      // commands (they double as the panel LED nets on the shelf board).
      ax_release_debug_bus();
      continue;
    }
    if (n < (int)sizeof(buf) - 1) buf[n++] = c;
    else overflow = 1;
  }
  net_loop();
}
