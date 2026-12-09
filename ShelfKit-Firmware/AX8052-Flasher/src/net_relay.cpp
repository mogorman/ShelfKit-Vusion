// Hub-over-IP bridge for the AX8052-Flasher.
//
// The hub's UART1 (kPinUartTxd/Rxd) is carried to the ShelfKit host as a
// WebSocket; short JSON text frames drive BOOT/RESET and the UART baud so the
// host can flash the hub over IP too. Configuration (Wi-Fi SSID + password, WS
// host + port + token) lives on the built-in web page / config AP, in NVS.
// Runs continuously next to the flasher console: the flasher's debug commands
// use the debug pins, so they coexist with this.

#include <Arduino.h>
#include <WiFi.h>
#include <WebServer.h>
#include <Preferences.h>
#include <WebSocketsClient.h>
#include <ESPmDNS.h>
#include <ArduinoOTA.h>

#include "config.h"
#include "ax_pins.h"
#include "hub.h"

// ── stored configuration (NVS) ───────────────────────────────────────────────
struct Cfg {
  uint8_t  configured;  // 1 = set up; 0 = present the config AP (config mode)
  char     name[16];    // this device's mDNS name -> http://<name>.local/
  char     ssid[33];
  char     pass[65];
  char     host[16];    // the ShelfKit server to dial
  uint16_t host_port;
  char     token[65];
  char     radio[8];    // "tag" or "cc1101"
  uint32_t magic;
};
static const uint32_t CFG_MAGIC = 0x53484B32;   // 'SHK2' (bumped: +radio field)
static Cfg cfg;
static Preferences prefs;

// The radio the hub uses. "tag" relays the AX8052 hub board's UART (the
// existing always-on bridge); "cc1101" runs the hub engine here over the
// CC1101. Selected on the web page / serial console, stored in NVS.
static bool cc1101Mode() { return cfg.radio[0] && strcmp(cfg.radio, "cc1101") == 0; }

static WebSocketsClient ws;
static WebServer server(80);
static bool wsConnected = false;
static bool apMode = false;
static bool otaStarted = false;
static uint32_t lastWifi = 0, lastWs = 0, lastAp = 0;

// Rolling log of the hub's UART bytes, for the /uart debug page. Filled always
// (even when the WS is down) so you can confirm the ESP32 is seeing the hub.
// All access is from the single loop task (push in net_loop, read in the web
// handler), so no locking is needed.
static uint8_t  g_uart_log[2048];
static uint16_t g_uart_log_len = 0;
static void uart_log_push(const uint8_t* p, int n) {
  if (n <= 0) return;
  if (n >= (int)sizeof g_uart_log) {            // new data alone fills the buffer
    memcpy(g_uart_log, p + n - sizeof g_uart_log, sizeof g_uart_log);
    g_uart_log_len = sizeof g_uart_log;
    return;
  }
  uint16_t keep = (uint16_t)(sizeof g_uart_log - n);   // bytes of the old tail to keep
  if (g_uart_log_len < keep) keep = g_uart_log_len;    // (buffer not full yet)
  memmove(g_uart_log, g_uart_log + (g_uart_log_len - keep), keep);
  memcpy(g_uart_log + keep, p, n);
  g_uart_log_len = (uint16_t)(keep + n);
}

static String uart_log_text() {
  String s;
  s.reserve(g_uart_log_len + 48);
  s += String(g_uart_log_len) + " bytes captured from hub UART (GPIO " +
       String(kPinUartRxd) + " rx / " + String(kPinUartTxd) + " tx):\n";
  for (uint16_t i = 0; i < g_uart_log_len; i++) {
    uint8_t c = g_uart_log[i];
    if (c == '\n') s += '\n';   // keep real line breaks (the <pre> page renders them)
    else s += (c >= 32 && c < 127) ? (char)c : '.';
  }
  return s;
}

static void serve_uart_page() {
  const char* html =
    "<html><head><meta charset=utf-8><title>hub UART</title>"
    "<meta name=viewport content='width=device-width'></head>"
    "<body style='margin:0;background:#111;color:#8f8;font-family:monospace'>"
    "<h3 style='padding:8px'>hub UART "
    "<button id=bx style='float:right;margin:4px' onclick='t()'>RX: off</button></h3>"
    "<pre id=c style='background:#000;margin:0;padding:10px;height:80vh;white-space:pre-wrap;word-break:break-all'></pre>"
    "<script>function t(){fetch('/rxdbg',{method:'post'}).then(function(r){return r.text();})"
    ".then(function(x){document.getElementById('bx').textContent="
    "(x.indexOf('rxdbg on')>=0)?'RX: on':'RX: off';});}"
    "async function p(){try{const r=await fetch('/uartlog');const e=document.getElementById('c');"
    "e.textContent=await r.text();e.scrollTop=e.scrollHeight;}catch(e){}}"
    "setInterval(p,500);p();</script></body></html>";
  server.send(200, "text/html", html);
}

// Active-low control lines, matching the flasher's boot dance (BOOT low over a
// reset pulse enters the hub's serial bootloader; nRST low resets).
static const int kBootIdle = 1, kBootActive = 0;
static const int kResetIdle = 1, kResetActive = 0;

// The host drives these through boot/reset control frames. They must be OUTPUTS
// while asserted (a digitalWrite on an INPUT pin drives nothing, so the
// bootloader never saw BOOT low and the app kept running). Release back to a
// pull-up so BOOT/PB3 is free for the tag's NFC field-detect in normal use.
static void driveBoot(int level) {
  pinMode(kPinBoot, OUTPUT);
  digitalWrite(kPinBoot, level);
}
static void releaseBoot(void) { pinMode(kPinBoot, INPUT_PULLUP); }
static void driveReset(int level) {
  pinMode(kPinResetN, OUTPUT);
  digitalWrite(kPinResetN, level);
}
static void releaseReset(void) { pinMode(kPinResetN, INPUT_PULLUP); }

// ── persist / load ───────────────────────────────────────────────────────────
static void saveCfg() { prefs.putBytes("c", &cfg, sizeof cfg); }

static void loadCfg() {
  prefs.begin("shk", false);
  memset(&cfg, 0, sizeof cfg);
  if (prefs.getBytes("c", &cfg, sizeof cfg) == sizeof cfg && cfg.magic == CFG_MAGIC) {
    if (!cfg.radio[0]) snprintf(cfg.radio, sizeof cfg.radio, "%s", HUB_RADIO);
    return;   // prefs stay open for saveCfg()
  }
  // first boot: seed defaults, marked not-yet-configured -> straight into config mode
  cfg.configured = 0;
  snprintf(cfg.name,   sizeof cfg.name,   "%s", ESP32_NAME);
  snprintf(cfg.ssid,   sizeof cfg.ssid,   "%s", WIFI_SSID);
  snprintf(cfg.pass,   sizeof cfg.pass,   "%s", WIFI_PASS);
  snprintf(cfg.host,   sizeof cfg.host,   "%s", HOST_ADDR);
  cfg.host_port        = HOST_PORT;
  snprintf(cfg.token,  sizeof cfg.token,  "%s", HUB_TOKEN);
  snprintf(cfg.radio,  sizeof cfg.radio,  "%s", HUB_RADIO);
  cfg.magic = CFG_MAGIC;
  saveCfg();
}

// ── network ──────────────────────────────────────────────────────────────────
static void connectWifi() {
  if (cfg.name[0]) WiFi.setHostname(cfg.name);   // must precede mode(): applied at the STA transition
  WiFi.mode(WIFI_STA);
  WiFi.begin(cfg.ssid, cfg.pass);
}

static void startAp() {
  String name = String("ShelfKit-hub-") + String(cfg.host_port);
  WiFi.mode(WIFI_AP_STA);                  // keep the STA side trying to connect
  WiFi.softAP(name.c_str());
  apMode = true;
}

// ── config web page ──────────────────────────────────────────────────────────
static String page() {
  String h;
  h.reserve(900);
  h += "<html><head><meta charset=utf-8><title>ShelfKit hub</title></head><body>";
  h += "<h2>ShelfKit hub</h2>";
  h += "<form method=post action=/config>";
  h += "SSID: <input name=ssid size=24 value=\"" + String(cfg.ssid) + "\">";
  h += " Password: <input name=pass type=password size=24 value=\"" + String(cfg.pass) + "\"><br>";
  h += "Device name: <input name=name size=16 maxlength=15 value=\"" + String(cfg.name) + "\">";
  h += " (this ESP, at http://<name>.local/)<br>";
  h += "Server host: <input name=host size=16 value=\"" + String(cfg.host) + "\">";
  h += " Port: <input name=port size=6 value=" + String(cfg.host_port) + "><br>";
  h += "Token: <input name=token size=40 value=\"" + String(cfg.token) + "\"><br>";
  h += "Radio: <select name=radio>";
  h += "<option value=tag" + String(strcmp(cfg.radio, "tag") == 0 ? " selected" : "") + ">tag (AX8052 hub UART)</option>";
  h += "<option value=cc1101" + String(strcmp(cfg.radio, "cc1101") == 0 ? " selected" : "") + ">cc1101</option>";
  h += "</select> &nbsp; (tag = relay the AX8052 hub; cc1101 = this ESP is the hub)<br>";
  bool onAp = apMode && WiFi.status() != WL_CONNECTED;
  IPAddress shown = onAp ? WiFi.softAPIP() : WiFi.localIP();
  h += "<p>WiFi " + String(WiFi.status() == WL_CONNECTED ? "up" : "down") +
       " &middot; WS " + String(wsConnected ? "up" : "down") +
       " &middot; " + (onAp ? "config AP: " : "IP: ") +
       shown.toString() +
       (cfg.name[0] ? " &middot; this ESP: http://" + String(cfg.name) + ".local/" : "") +
       "</p>";
  h += "<p><a href=/uart>live hub UART console &rarr;</a></p>";
  h += "<p><input type=submit value=Save + reboot></form>";
  h += "<p><form method=post action=/reboot style=display:inline>"
       "<input type=submit value=Reboot module></form> ";
  h += "<form method=post action=/device-reset style=display:inline>"
       "<input type=submit value=Reboot device></form></p>";
  h += "<p><form method=post action=/factory-reset style=display:inline>"
       "<input type=submit value=Factory reset style=border-color:#b00></form> "
       "wipes all settings and reboots to the config AP</p>";
  h += "</body></html>";
  return h;
}

static void handleConfig() {
  cfg.configured = 1;
  String nm = server.arg("name");
  snprintf(cfg.name,   sizeof cfg.name,   "%s", nm.length() ? nm.c_str() : ESP32_NAME);
  snprintf(cfg.ssid,   sizeof cfg.ssid,   "%s", server.arg("ssid").c_str());
  snprintf(cfg.pass,   sizeof cfg.pass,   "%s", server.arg("pass").c_str());
  snprintf(cfg.host,   sizeof cfg.host,   "%s", server.arg("host").c_str());
  snprintf(cfg.token,  sizeof cfg.token,  "%s", server.arg("token").c_str());
  long port = server.arg("port").toInt();
  cfg.host_port = (uint16_t)(port < 1 ? 1 : port > 65535 ? 65535 : port);
  String rd = server.arg("radio");
  if (rd.length() && (rd == "cc1101" || rd == "tag"))
    snprintf(cfg.radio, sizeof cfg.radio, "%s", rd.c_str());
  else
    snprintf(cfg.radio, sizeof cfg.radio, "%s", "tag");
  cfg.magic = CFG_MAGIC;
  saveCfg();
  server.send(200, "text/plain", "Saved. Rebooting...");
  delay(300);
  ESP.restart();
}

// ── actions shared by the web page and the serial console ───────────────────
static void doRestart() {
  delay(300);
  ESP.restart();
}

static void doDeviceReset() {               // pulse the hub's RESET_N (comes back in firmware)
  driveReset(kResetIdle);
  driveReset(kResetActive);
  delay(100);
  driveReset(kResetIdle);
  releaseReset();
}

static void doEnterBootloader() {           // hold BOOT through a reset (the flasher's recipe)
  driveReset(kResetIdle);
  driveBoot(kBootActive);
  driveReset(kResetActive);
  delay(100);
  driveReset(kResetIdle);
  delay(100);
  driveBoot(kBootIdle);
  releaseBoot();
}

static void doFactoryReset() {
  prefs.clear();
}

static void webReboot()     { server.send(200, "text/plain", "Rebooting module..."); doRestart(); }
static void webDeviceReset(){ doDeviceReset(); server.send(200, "text/plain", "Rebooting device..."); }
static void webFactoryReset(){ server.send(200, "text/plain", "Factory reset. Rebooting..."); doFactoryReset(); doRestart(); }

// ── the bridge ───────────────────────────────────────────────────────────────
// Control frames from the host are short JSON objects; the hub's UART bytes are
// not. That keeps text control and binary data apart without a type channel.
static bool looksLikeControl(const uint8_t* p, size_t n) {
  return n > 0 && n < 64 && p[0] == '{' && p[n - 1] == '}';
}

// The integer following "key" in a JSON-ish string, or -1 when the key is absent.
static long jsonNum(const String& s, const char* key) {
  String needle = String('"') + key + '"';
  int at = s.indexOf(needle);
  if (at < 0) return -1;
  at = s.indexOf(':', at + needle.length());
  if (at < 0) return -1;
  return s.substring(at + 1).toInt();
}

// Current relayed UART rate. A baud change must end() first: re-beginning an
// already-open ESP32 UART can leave it on the old rate.
static uint32_t uartBaud = 115200;
static void setUartBaud(uint32_t baud) {
  if (baud == uartBaud) return;
  Serial1.end();
  Serial1.begin(baud, SERIAL_8N1, kPinUartRxd, kPinUartTxd);
  uartBaud = baud;
}

static void applyControl(const String& s) {
  long baud = jsonNum(s, "baud");
  if (baud > 0) setUartBaud((uint32_t)baud);
  long boot = jsonNum(s, "boot");
  if (boot >= 0) {
    if (boot) driveBoot(kBootActive);
    else { driveBoot(kBootIdle); releaseBoot(); }
  }
  long reset = jsonNum(s, "reset");
  if (reset >= 0) {
    if (reset) driveReset(kResetActive);
    else { driveReset(kResetIdle); releaseReset(); }
  }
}

static void onEvent(WStype_t type, uint8_t* payload, size_t length) {
  switch (type) {
    case WStype_CONNECTED:
      wsConnected = true;
      if (cc1101Mode()) hub::reannounce();   // a (re)attached server hears the banner without a 'V' probe
      break;
    case WStype_DISCONNECTED:
    case WStype_ERROR:
      wsConnected = false;
      break;
    case WStype_TEXT:
    case WStype_BIN:
      if (looksLikeControl(payload, length)) {
        applyControl(String((const char*)payload, length));
      } else if (length) {
        if (cc1101Mode()) {
          hub::feed(payload, length);                   // the ESP is the hub
        } else {
          Serial1.write(payload, length);               // relay to the AX8052 hub
          // The AX8052 serial bootloader's 'R' runs the application, which
          // re-inits its UART at 115200 immediately. Switch now so its boot
          // banner is captured at the right rate; the server's reopen-baud
          // arrives too late and would leave it reading garbage.
          if (length == 1 && payload[0] == 'R' && uartBaud == 38400) {
            Serial1.flush();
            setUartBaud(115200);
          }
        }
      }
      break;
    default:
      break;   // fragmented frames are dropped (the host sends complete frames)
  }
}

// ── serial console (a mirror of the web page) ───────────────────────────────
static void printNetStatus() {
  bool onAp = apMode && WiFi.status() != WL_CONNECTED;
  IPAddress shown = onAp ? WiFi.softAPIP() : WiFi.localIP();
  Serial.print("wifi=");   Serial.print(WiFi.status() == WL_CONNECTED ? "up" : "down");
  Serial.print(" ws=");    Serial.print(wsConnected ? "up" : "down");
  Serial.print(" ");       Serial.print(onAp ? "config AP " : "ip ");
  Serial.println(shown.toString());
}

static void printNetConfig() {
  Serial.print("name=");  Serial.println(cfg.name);
  Serial.print("ssid=");  Serial.println(cfg.ssid);
  Serial.print("ws=");    Serial.print(cfg.host); Serial.print(':'); Serial.println(cfg.host_port);
  Serial.print("token="); Serial.println(cfg.token);
  Serial.print("radio="); Serial.println(cfg.radio);
}

bool net_handle(const char* cmd, const char* arg1) {
  if (strcmp(cmd, "net") == 0)    { printNetStatus();          return true; }
  if (strcmp(cmd, "config") == 0) { printNetConfig();           return true; }
  if (strcmp(cmd, "wifi") == 0) {
    if (arg1 && strcmp(arg1, "ap") == 0) { startAp(); Serial.println("config AP started"); }
    else printNetStatus();
    return true;
  }
  if (strcmp(cmd, "ap") == 0)     { startAp(); Serial.println("config AP started"); return true; }
  if (strcmp(cmd, "reboot") == 0) { Serial.println("rebooting module..."); doRestart(); return true; }
  if (strcmp(cmd, "device") == 0) { doDeviceReset();       Serial.println("hub reset (firmware)"); return true; }
  if (strcmp(cmd, "boot") == 0)   { doEnterBootloader();   Serial.println("hub into serial bootloader"); return true; }
  if (strcmp(cmd, "factory") == 0){ Serial.println("factory reset..."); doFactoryReset(); doRestart(); return true; }
  if (strcmp(cmd, "radio") == 0) {
    if (arg1 && (strcmp(arg1, "tag") == 0 || strcmp(arg1, "cc1101") == 0)) {
      snprintf(cfg.radio, sizeof cfg.radio, "%s", arg1);
      cfg.magic = CFG_MAGIC;
      saveCfg();
      Serial.printf("radio -> %s, rebooting...\n", arg1);
      doRestart();
    } else {
      Serial.print("radio="); Serial.println(cfg.radio);
      Serial.println("radio tag | cc1101   (sets the hub backend, reboots)");
    }
    return true;
  }
  return false;
}

// ── lifecycle ────────────────────────────────────────────────────────────────
void net_init(void) {
  loadCfg();
  ws.onEvent(onEvent);

  // Leave the hub running: BOOT and RESET_N released (a later reset runs the
  // app). applyControl switches them to outputs only while a flash drives them.
  pinMode(kPinBoot, INPUT_PULLUP);
  pinMode(kPinResetN, INPUT_PULLUP);

  if (cfg.configured) {
    connectWifi();
  } else {
    startAp();                  // first boot / no creds: present the portal right away
  }

  // Advertise this ESP as <name>.local so the web page is reachable at
  // http://<name>.local/ without needing to know its IP.
  if (cfg.name[0]) {
    MDNS.begin(cfg.name);
    MDNS.addService("http", "tcp", 80);
  }

  Serial1.begin(115200, SERIAL_8N1, kPinUartRxd, kPinUartTxd);

  server.on("/", HTTP_GET, []() { server.send(200, "text/html", page()); });
  server.on("/config", HTTP_POST, handleConfig);
  server.on("/reboot", HTTP_POST, webReboot);
  server.on("/device-reset", HTTP_POST, webDeviceReset);
  server.on("/factory-reset", HTTP_POST, webFactoryReset);
  server.on("/uart", HTTP_GET, serve_uart_page);
  server.on("/uartlog", HTTP_GET, []() { server.send(200, "text/plain", uart_log_text()); });
  server.on("/rxdbg", HTTP_POST, []() {
    bool on = hub::rxDebugToggle();
    server.send(200, "text/plain", on ? "rxdbg on\n" : "rxdbg off\n");
  });
  server.begin();

  if (cc1101Mode()) {
    hub::begin();   // bring up the CC1101 and print the hub banner (pumped to the WS)
    Serial.println("net: hub-over-IP up, backend=cc1101 (this ESP is the hub)");
  } else {
    Serial.println("net: hub-over-IP up, backend=tag (relaying the AX8052 hub UART)");
  }
}

void net_loop(void) {
  uint32_t now = millis();
  server.handleClient();

  if (now - lastWifi > 3000) {
    lastWifi = now;
    if (WiFi.status() != WL_CONNECTED) {
      if (cfg.configured) {
        if (!apMode && now - lastAp > 8000) {
          lastAp = now;
          startAp();                      // configured but no Wi-Fi: fall back to a portal
        }
        connectWifi();                    // keep the STA side trying to connect
      }
    }
  }
  // Wi-Fi OTA (flash.sh ota pushes to <host>:3232). Start the listener the first
  // time the STA link is up (its UDP socket needs a live connection), then
  // service it every pass so an upload can take over; ArduinoOTA reboots on a
  // good image to apply the new OTA slot.
  if (!otaStarted && WiFi.status() == WL_CONNECTED) {
    if (cfg.name[0]) ArduinoOTA.setHostname(cfg.name);
    ArduinoOTA.begin();
    otaStarted = true;
    Serial.println("ota: ready on port 3232");
  }
  ArduinoOTA.handle();

  if (WiFi.status() == WL_CONNECTED && !wsConnected && now - lastWs > 2000) {
    lastWs = now;
    ws.begin(String(cfg.host), cfg.host_port, String("/?token=") + cfg.token);
  }
  ws.loop();

  // Hub output -> log (always, for the /uart page) and -> host when the WS is up.
  // cc1101: the ESP runs the hub engine; tag: the AX8052 hub's UART is the source.
  if (cc1101Mode()) {
    hub::loopStep();
    uint8_t buf[256];
    size_t got = hub::take(buf, sizeof buf);
    if (got) {
      uart_log_push(buf, (int)got);
      if (wsConnected) ws.sendBIN(buf, got);
    }
  } else if (Serial1.available()) {
    uint8_t buf[256];
    int avail = Serial1.available();
    int n = avail > (int)sizeof(buf) ? (int)sizeof(buf) : avail;
    int got = Serial1.readBytes(buf, n);
    if (got > 0) {
      uart_log_push(buf, got);
      if (wsConnected) ws.sendBIN(buf, got);
    }
  }
  delay(1);   // yield so the Wi-Fi / WS tasks keep scheduling (the flasher loop was a tight spin)
}
