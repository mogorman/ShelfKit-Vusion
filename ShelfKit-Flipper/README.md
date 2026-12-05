# ShelfKit-Flipper

A Flipper Zero app that **is the ShelfKit hub**: it talks to the tags on the
Flipper's own internal **CC1101 sub-GHz radio** (868.3 MHz, 2-FSK, 100 kbit/s)
and to the ShelfKit server on its **USB serial port**, speaking the same hub
command protocol as the AX8052 hub. The server is the master; the Flipper just
drives the air. No board, no UART, no Wi-Fi bridge.

- **`shelflink_rf.{h,c}`** — the on-air frame, byte-for-byte the AX8052 hub's
  (preamble `0x7E`×14, syncword `CC AA CC AA`, length, 3-byte address,
  shelflink header, CRC-16/ANSI). Host-tested: it round-trips and hits the
  tag's `0xB001` CRC residue check.
- **`shelfkit_subghz.{h,c}`** — brings the CC1101 up in that profile and
  transmits frames as raw-FIFO 2-FSK, so a tag's AX5043 demodulates them.
- **`shelfkit.c`** — the hub command loop over USB-CDC: `P`→`PONG`,
  `S`/`B`→reliable DATA frames→`SENT <addr> ok att=1`, `D`→`OK img`.
- **`shelfkit_usbc.{h,c}`** — the USB-CDC end (the wire to the server).

This is the **transmit side**. A blink on a real tag is the fastest confirmation
that the whole RF path is right. Tag polls (RX, `POLL src=…` up to the server)
are not handled yet.

## Using it

1. Run the app on the Flipper (it takes the USB console).
2. Plug in; it appears as a serial port.
3. Point the server's **hub** pane at that port (`hub=<port>`) and open it.
   `P`→`PONG`, and image pushes (`S`/`B`) go to the tags over the air.

Blink a tag (RF test): send the hub an `S` line with the blink payload
`S<addr:4><0e><count><chk>` (e.g. tag `0100`, 3 blinks → `S01000E03` + checksum).

## The on-device-tuned piece

The CC1101 must transmit 2-FSK at **100 kbit/s / 25 kHz deviation**. The Flipper
ships no such preset, so `shelfkit_subghz.c` carries a hand-derived register set.
The **four modulation/data-rate registers** (`SKZ_MDMCFG2/1/0` + `SKZ_DEVIATN`,
the 100 kbit/s value `DR=0x9EC780` split across them) are the only thing a real
tag can confirm — if a tag won't blink, tune there first; everything else is
standard CC1101 2-FSK. The on-air length field also has an assumption
(`SRRF_LEN_INCLUDES_CRC` in `shelflink_rf.h`) that only a tag settles.

## Build

```
python build.py            # -> ../Release/shelfkit.fap
```

First build downloads the SDK + ARM toolchain via ufbt; later builds are
incremental. Copy `Release/shelfkit.fap` to the Flipper's `ext/apps` folder and
run it.

## Roadmap

- [x] **Step 1** — on-air protocol core (`shelflink_rf`), host-verified.
- [x] **Step 2** — CC1101 TX + hub command loop over USB-CDC. Ships as a
  transmit-side hub (image pushes, blink).
- [ ] **Step 3** — RX: demodulate tag polls (`POLL src=…`) and forward them up,
  so the server sees the fleet and can confirm ACKs (`att=…`).
- [ ] **Step 4** — reliable TX: wait for the tag's ACK over RX before reporting
  `ok`, with retry + `att=N` like the AX8052 hub.
- [ ] **Step 5** — flasher over the radio (enter-boot sequence, 38400 `?`→`K`→
  HEX→`R`), picked from `/shelfkit/*.hex`.

## Files

`shelfkit_config.h` (CDC interface, pins), `application.fam` (ufbt manifest).
`shelfkit_serial.{h,c}` is the old expansion-UART transport — unused in CC1101
hub mode, kept for the radio flasher.
