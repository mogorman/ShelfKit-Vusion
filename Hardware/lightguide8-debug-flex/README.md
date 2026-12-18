# LightGuide 8 debug flex

Flex PCB that sits on the LightGuide 8 tag over its two guide holes and
connects the nine arrowed test pads to a 1x9 2.54 mm header on a tail past the
bottom edge.

## Files

| File | Purpose |
|---|---|
| `lightguide8-debug-flex.kicad_pcb` | KiCad board |
| `lightguide8-debug-flex.kicad_pro` | KiCad project |

## Geometry

Coordinates are relative to the midpoint between the two guide holes
(+X right, +Y down):

| Item | Value |
|---|---|
| Outline | 24 x 28 mm rectangle, 0.1 mm flex |
| Guide holes | 2x NPTH 1.5 mm at (0, -1.5) and (0, +1.5) |
| Test pads | 1.0 mm ENIG copper, 2.0 mm pitch, 3x2 per side |
| Left grid columns | x = -7.5, -5.5, -3.5 mm (outer to inner) |
| Right grid columns | x = +3.5, +5.5, +7.5 mm (inner to outer) |
| Grid rows | y = -1.0 mm (top), +1.0 mm (bottom) |
| Tag bottom edge | y = +11 mm (10 mm below bottom pad row) |
| Tail | y = +11 to +23 mm (12 mm past tag edge) |
| Header | 1x9 SMD, 2.54 mm pitch, 1.5 x 3.0 mm pads, centered at (0, +20.5) |
| Routing | single routed copper side (B.Cu), 0.25 mm traces, 0.2 mm clearance |

Guide holes, test pads and header are bottom-side features; silkscreen labels
are on top. The unarrowed right-side pads are not populated.

## Pinout

Header pins left to right:

| Pin | Signal | Test pad (x, y) |
|---|---|---|
| 1 | RX | (-7.5, -1.0) |
| 2 | DBG ENA | (-7.5, +1.0) |
| 3 | TX | (-5.5, -1.0) |
| 4 | RST | (-5.5, +1.0) |
| 5 | +3V3 | (-3.5, -1.0) |
| 6 | PB3 | (-3.5, +1.0) |
| 7 | DATA | (+3.5, -1.0) |
| 8 | CLK | (+5.5, +1.0) |
| 9 | GND | (+7.5, +1.0) |

## Fabrication notes

- 2-layer polyimide flex, 0.1 mm total thickness; only B.Cu is used.
- ENIG finish for the 1 mm contact pads; no paste on test pads.
- Add a stiffener behind the 1x9 SMD header if the fab supports it.
- Pin 1 is the leftmost header pad; `PIN1` and the signal names are on top silk.

## Checks

```sh
devbox run -- kicad-cli pcb drc Hardware/lightguide8-debug-flex/lightguide8-debug-flex.kicad_pcb
```
