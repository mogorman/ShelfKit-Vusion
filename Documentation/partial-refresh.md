# Partial refresh

A Europa can change its black and white pixels in **about 2 s, without the flashing**, instead of the
15 s of a full refresh. The server chooses by itself which of the two a picture gets. Built and
measured on tag AC09 (Vusion 2.6", panel GDEW026Z39) on 2026-12-26. From firmware 1.3.0-93.

## When a picture gets one

All of these, otherwise it is a full refresh (`ShelfKit-Server/shelfkit/partial.py`):

- the tag is a Europa with firmware 1.3.0-93 or newer, and *Settings > Screen updates* has it on;
- the server knows what is on the glass. It keeps that in memory, so the first picture after a
  restart of the server or the tag is a full one;
- the red parts are the same in both pictures;
- at most 30 % of the pixels change, and at least one. Sending the same picture again is a way to
  ask for a clean redraw, so that is a full refresh too;
- fewer than 10 partial refreshes since the last full one, and that one was less than 24 hours ago;
- the transfer is not much bigger than the whole picture would be.

The limits of 10 and 24 hours are careful choices, not measured ones: each partial refresh leaves a
little ghosting, and the panel's maker asks for a full refresh once a day.

The transfer is not shorter: the tag has no room to keep a picture, so the server sends the old
black/white plane and the new one.

## How it stays right

The tag remembers checksums of what it shows. A partial refresh carries the old plane and a checksum
of the red one. When either differs, the tag draws nothing and reports `img=5` at its next check-in;
the server then sends the whole picture. The message is `SM_IMG_PARTIAL` in
`ShelfKit-Firmware/common/shelflink/inc/shelfmsg.h`. On a locked tag it is covered by the same proof
as the picture ([wireless-security.md](wireless-security.md)).

**Tried on AC09 (unlocked):** ordinary template updates chose full, partial, partial, full (red text
changed), partial, partial. With a wrong checksum sent on purpose it reported `img=5/0`, drew nothing,
and got the whole picture at its next check-in. On a *locked* tag it has only run in the simulation
(`tests/tagkey_sim_test.py`).

## The waveform

The controller (IL0373 family) runs in black/white mode with waveforms from its registers. Each pixel
gets the table of its change. Pixels that stay get no voltage, so unchanged parts don't flash and red
ink is left alone.

| Register | Pixel goes from | Levels |
|---|---|---|
| `0x21`, `0x24` | white to white, black to black | nothing |
| `0x22` | black to white | `0x62` |
| `0x23` | white to black | `0x91` |

**Table format.** The datasheet leaves it out. This was measured by timing BUSY against each byte, and
it is *not* the format of the black/white GDEW026T0:

```
[n, levels, tA, tB, nAB, tC, tD, nCD]
time = n * ((tA + tB) * nAB + (tC + tD) * nCD) * about 6.2 ms
levels: 2 bits per phase, A in the top ones: 00 nothing, 01 to black, 10 to white
```

Ours is `[1, levels, 20, 20, 4, 0, 120, 1]`: four quick flips, then 120 frames to the new colour.
BUSY lasts 1.75 s. Other settings: PSR `0xBF`, source voltages `0x2B`, VCOM `0x12`, frame rate `0x3A`,
border floating (`0x50` = `0x17`). See `jupiter/europa/src/panels/gdew026z39.h`.

**How it was chosen.** Eight waveforms next to each other on one tag, judged from photos. Two went on:

| | Time | After one update | After 12 updates each |
|---|---|---|---|
| A: 80 frames there, 80 back | 1.0 s | white slightly pink-grey | clear pink smudges |
| **B: the one above** | 1.75 s | the cleanest white, black without a red tint | only faint traces |

Longer pushes to black pull red ink along: the black turns reddish.

The server keeps both tables as named presets: `SM_IMG_PARTIAL_WAVE_CLEAN` (the default) and
`SM_IMG_PARTIAL_WAVE_FAST` (the 1.0 s table, opt-in). A tag that supports presets says so with
`SM_PF_PARTIAL_PRESET` in its extended poll. The server sends the preset in an extended
`SM_IMG_PARTIAL` BEGIN (`[BEGIN, SM_IMG_PARTIAL, crc lo, crc hi, preset]`) only when the tag has
the flag; older tags keep the original 4-byte message and the clean waveform. The fast preset is
noticeably more ghosted, so it is off by default (`Settings > Screen updates`).

## Other panels and red

- **Red on Europa**: not done. The controller has four tables to give out, so in principle they could be
  "leave", "to white", "to black" and "to red". Red ink needs a long push at a low voltage, and it is
  unproven that the controller applies its red voltage in this mode. It would also be several times
  slower than black and white. It needs its own experiment.
- **Callisto** (Pervasive Displays E2213JS0): not done, looks possible. The maker documents only full
  refreshes for this film, fast ones only for its black/white panels. Its commands and settings look like
  those of the UC8151C, which takes waveforms from registers, but which chip it has is not confirmed.
- **Ganymede**: no, see [ganymede-bringup.md](ganymede-bringup.md).
