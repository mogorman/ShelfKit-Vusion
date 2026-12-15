# Hub protocol — CC1101 hub on the ESP32-S3

The ESP32 flasher firmware (`ShelfKit-Firmware/AX8052-Flasher`) now runs the ShelfKit
hub directly. The hub engine is a port of `probes/galileo/src/main.c` (same host line
protocol, same ShelfLink request/response state machine) onto a polled **CC1101**
radio instead of the AX8052 board's AX5043. It talks to **unmodified** AX5043 (Vusion)
tags over one byte-identical 868.3 MHz air frame — see [wireless-link.md](wireless-link.md)
for the tag-side protocol this interops with.

The radio backend is selectable per device (`Cfg.radio`):

- **`tag`** (default) — the existing pass-through relay: AX8052 board on Serial1 ⇄
  web host. Unchanged.
- **`cc1101`** — this document. The ESP32 *is* the hub: it runs the link layer and the
  host line protocol and drives a CC1101 module.

## Where the code lives

```
AX8052-Flasher/
  src/cc1101.cpp        CC1101 driver: SPI, fixed-length 43-byte framing, TX/RX, RSSI
  src/sl_frame.c        the byte-exact air frame + CRC-16/MODBUS (pure C, host-tested)
  src/hub.cpp           the hub engine: link layer + host line protocol (polled)
  include/hub.h         node/net ids, tunables; hub::begin/feed/loopStep/take/busy
  include/sl_frame.h    wire layout + frame build/parse API
  include/hub_pins.h    CC1101 GPIO map
  tools/test_sl_frame.c frame + CRC host test          (gcc, no hardware)
  tools/test_hub.cpp    engine host test, stubbed radio + clock (g++)
```

## Air frame (tag ⇄ hub)

Identical to the AX5043 frame so either radio can talk to the other. One frame on air:

```
[0]    len        = 9 + data_len   (counts itself + addr + sl frame, not the CRC)
[1]    dest node id, low byte
[2]    dest node id, high byte
[3]    network id (0x5A)
[4]    version (high nibble = 1) | type (low nibble)     <- sl frame begins
[5]    flags           bit0 = retry
[6]    source node id, low byte
[7]    source node id, high byte
[8]    sequence number
[9..]  data, 0..32 bytes
[n-2]  crc low        = ~crc & 0xFF
[n-1]  crc high       = (~crc >> 8) & 0xFF
```

`n = 11 + data_len` (11..43). `crc = slf_crc16()` over bytes `[0 .. n-3]` — everything
before the two CRC bytes; the two bytes are the **bit-inverted** CRC, low byte first.
Re-running the CRC over the whole frame yields the fixed residual `0xB001`.

**Two deliberate differences from the AX5043, both on the hub side only** (the tag
never sees them):

- **CRC is software CRC-16/MODBUS** (reflected poly `0xA001`, init `0xFFFF`, LSB-first)
  — the exact `crc_crc16()` the AX5043 engine appends. The CC1101's own hardware
  CRC-16 is a different fixed algorithm, so it is left off and the hub checks the
  frame in software.
- **Fixed-length 43-byte framing.** The AX5043 length byte is `txbuffer_len`
  (`lenoffs = 0`) = `9 + data_len` = `total − 2`; the CC1101 variable-length mode
  would expect the count of bytes *after* the length byte, so the two length
  conventions are incompatible. The hub instead runs the CC1101 in fixed-length mode
  (43 bytes): it ignores the length byte, captures 43 bytes, and parses the real frame
  as the first `wire[0] + 2` bytes, discarding the zero padding. This works in both
  directions — an AX5043 tag sends a shorter frame in the same 43-byte slot and the
  hub recovers it from its own length byte.

Sync word is `CC AA` (SYNC1=`0xCC`, SYNC0=`0xAA`), stretched to a 32-bit `CC AA CC AA`
by the `MDMCFG2` sync mode `30/32` (0x40 in that byte), matching the AX5043.

## Messages (who sends what)

| Type | Value | From | To | Answered by |
|---|---|---|---|---|
| `POLL`     | 1 | **tag**  | hub | `POLL_RSP` (hub) |
| `POLL_RSP` | 2 | **hub**  | tag | — (one-shot) |
| `DATA`     | 3 | **hub** (initiator) | tag | `ACK` (tag) |
| `ACK`      | 4 | **tag**  | hub | — |

Hub node id `0x0001`; tags use `0x0100` and up. Network id `0x5A`. A frame is only
processed if its network id and destination address match the hub's.

Payloads are the same `shelfmsg.h` fields as the tag link (see
[wireless-link.md](wireless-link.md)):

- **POLL** (tag→hub, 8 B): uptime (u16 LE), attempts of the previous poll, RSSI of the
  hub's previous answer (i8), supply voltage (u16 LE), image checksum (u16 LE).
- **POLL_RSP** (hub→tag, 3 B): command (`0` none / `1` "data follows, stay awake"),
  RSSI the hub measured (i8), delay hint in 10 s units.
- **DATA** (hub→tag): image / firmware / id / wipe opcodes, 0..32 B payload.

### Reliability

- **Initiator (hub):** transmit, open a `HUB_RSP_TIMEOUT_MS` response window; if nothing
  matching (source **and** sequence) arrives, wait a random `5 + (0..HUB_BACKOFF_MS·attempt)`
  ms and retransmit (same sequence, retry flag set) up to `HUB_MAX_ATTEMPTS`, then report
  no-response.
- **Responder (tag):** answers `POLL` immediately; auto-ACKs `DATA` (duplicates too, so a
  lost ACK is repaired) and delivers the payload once.
- **Dedupe:** last sequence per source, 8 sources, round-robin eviction (tag→hub POLL/DATA).

## Host line protocol (host ⇄ hub)

The hub exposes the **same** hex line protocol as the Vusion hub. One command in flight,
`\n`-terminated, checksummed; the host waits for the reply. On the ESP32 this protocol
rides the WebSocket transport below (not a physical UART), but the byte contract is
identical.

| Line (host → hub) | Hub does |
|---|---|
| `P` | answers `PONG` |
| `V` | re-prints the banner |
| `Q<addr:4>` | **pre-arm** node `addr`: its next `POLL` reply carries `cmd=1` (stay awake) |
| `L<hh>` | set the POLL_RSP delay hint to `hh·10` s for all tags |
| `S<addr:4><payload 0..32 B><chk:2>` | reliable `DATA` to `addr` (retries), then `SENT <addr> ok\|fail att=N` |
| `B<addr:4><count><(len payload)…><chk:2>` | batch up to 16 `DATA` frames back to back, then `SENT <addr> ok att=N` |

`chk` = two's-complement byte sum (sum of all line bytes ≡ 0). A bad line gets
`ERR len\|hex\|chk\|addr\|busy\|full\|cmd\|send` and is ignored; the host resends.
`D` (panel) and `T` (probe) need the AX8052 board, so the CC1101 hub answers `ERR cmd`.

Example:

```
host:  Q0100            # 0x0100 is asleep; wake it on its next poll
        S0100010203fc    # DATA to 0x0100, payload [01 02 03], chk fc
hub:   PONG
        OK data
        POLL src=0100 seq=08 rssi=-35 up=6s att=1 hubrssi=-35 vdd=0fa0 imgchk=1234
        RSP 0100 cmd=01
        SENT 0100 ok att=1
```

### Hub log lines (hub → host)

- `*** ShelfKit hub, node 0001 net 5a radio=cc1101 batch=1 fw=...` (banner)
- `radio ok, listening` / `radio init failed, no cc1101`
- `POLL src=<4> seq=<2> rssi=<d>[ retry][ dup] up=<n>s att=<n> hubrssi=<d> vdd=<4> imgchk=<4>`
- `RSP <addr:4> cmd=<0|1>` (a tag's poll was answered)
- `DATA src=<4> ...` (+ `flash=<hex>` when the payload is a flash-dump read)
- `SENT <addr:4> ok\|fail att=N`
- `BAT <i>/<n> no ack` (a batch frame failed)

## Host transport (WebSocket)

The ESP32 **dials the ShelfKit server as a WebSocket client** (the server is the WS
server). Frame types:

- **binary frames** = the hub UART bytes: host sends line commands, hub returns the log
  lines above.
- **text frames** = JSON control from the host (any `{…}` under 64 bytes):
  `{"baud":N}` sets the AX8052 relay UART baud; `{"boot":0|1}` and `{"reset":0|1}`
  drive the BOOT / RESET pins (level).

The server (`ShelfKit-Server/shelfkit/`) parses the log lines with
`^POLL src=([0-9a-fA-F]{4})\b` and `^SENT ([0-9a-fA-F]{4}) (ok|fail) att=(\d+)`; the
split is on `\n` then `.strip()`.

## Backend selection

- `Cfg.radio` = `"tag"` or `"cc1101"` (default `"tag"`), chosen on the existing web
  config page; a `radio <tag|cc1101>` serial command also sets it (reboots to apply).
- `CFG_MAGIC` is `0x53484B32` (`'SHK2'`); bumping it from the old value re-seeds NVS on
  an existing device (one-time reconfig).
- `cc1101Mode()` routes the WS bytes: `tag` = the existing Serial1 relay; `cc1101` = the
  hub engine (`hub::begin()` + `hub::feed()`/`hub::loopStep()`/`hub::take()` in the loop,
  output also mirrored to the `/uart` log). Single-task, no locks.
- CC1101 pins (`hub_pins.h`): SCK=11, MISO=12, MOSI=13, CS=14, GDO0=16, GDO2=17;
  SPI MODE0 @ 8 MHz; no HW reset line (SRES via the `0x30` register). No overlap with the
  AX8052 debug pins.

## Status

- **Verified (host):** `sl_frame` frame+CRC test passes (`sl_frame: OK`, 14-byte
  residual vector); `test_hub` drives the real engine through the full line protocol
  (P / POLL→POLL_RSP / Q pre-arm / S reliable DATA→ACK / bad chk) and byte-checks the
  frames the hub puts on the air (`hub: OK`). Firmware builds for `esp32-s3-turbo3`
  (Flash ~85 %, RAM ~37 %).
- **Bring-up (needs the radio on the bench):** the CC1101 register values
  (deviation, XOSC/PA, RSSI scaling) and the fixed-length/sync framing are a documented
  starting point in `cc1101.cpp`, not yet measured. RSSI dBm is the raw register 0x37
  reported as-is until calibrated.
