# LightGuide 8 debug flex

Flex PCB that sits on the LightGuide 8 tag over its two guide holes and
connects the nine arrowed test pads to an ESP32-S3 Super Mini soldered by its
two side castellation rows on a tail past the bottom edge.

## Files

| File | Purpose |
|---|---|
| `lightguide8-debug-flex.kicad_pcb` | KiCad board |
| `lightguide8-debug-flex.kicad_pro` | KiCad project |

## Geometry

Coordinates below are relative to the centre of the top guide hole,
with +X right and +Y down the flex.

| Item | Value |
|---|---|
| Outline | Symmetric about the guide-hole axis: 17.6 mm top section, equal 45 degree shoulders to a 22.6 mm module tail; 54.6 mm tall, 0.1 mm flex |
| Guide holes | 2x PTH 1.9 mm pad / 1.5 mm drill (0.2 mm annular ring, covered by solder mask) at (0, 0) and (0, +3.5) |
| Test pads | 1.0 mm ENIG PTH, 0.4 mm drill, exposed both sides, 2.0 mm vertical pitch |
| Left columns | x = -6.0, -4.0 mm (outer to inner) |
| Right columns | x = +3.5, +5.5, +7.5 mm |
| Pad rows | y = 0, +2.0, +4.0 mm |
| Tag bottom edge | y = +14.0 mm (10 mm below bottom pad row) |
| Flex tail end | y = +52.2 mm (38.2 mm past tag edge) |
| ESP32 board | 18 x 23.5 mm, x = +/-9 mm, y = +28.0 to +51.5 mm, USB faces the tail end |
| Castellation pads | 18x oval 1.6 x 2.1 mm on F.Cu, 2x9 at 2.54 mm pitch, x = +/-9 mm, first row y = +30.18 mm |
| Routing | F.Cu + B.Cu, 0.4 mm tracks, 0.2 mm clearance, 0.7/0.3 mm untented vias, 45 degree bends |

The guide-hole spacing is taken as 3.5 mm from the photo scale: with the 2 mm
pad pitch and 10 mm bottom margin, the photo gives 3.5 mm centre-to-centre for
the holes. If calipers say 3.0 mm, adjust this before ordering.

## Tag test pads

Only the arrowed pads are placed. The left top-outer pad and the right
middle-row pads are left unconnected.

| Signal | Test pad (x, y) |
|---|---|
| RX | (-4.0, 0) |
| +3V3 | (+3.5, 0) |
| TX | (-6.0, +2.0) |
| RST | (-4.0, +2.0) |
| DBG ENA | (-6.0, +4.0) |
| PB3 | (-4.0, +4.0) |
| DATA | (+3.5, +4.0) |
| CLK | (+5.5, +4.0) |
| GND | (+7.5, +4.0) |

## ESP32-S3 Super Mini footprint

All 18 side castellation pads are present to hold both edges of the module.
No underside pads are included, and only the nine tag signals are wired.
The module is viewed from above with its USB connector facing the tail end.

| Side (top to bottom) | Castellation labels |
|---|---|
| Left row (x = -9) | GPIO8, GPIO9, GPIO10, GPIO11, GPIO12, GPIO13, 3V3, GND, 5V |
| Right row (x = +9) | GPIO7, GPIO6, GPIO5, GPIO4, GPIO3, GPIO2, GPIO1, RX, TX |

Connections used:

| Tag signal | ESP32 pad |
|---|---|
| TX | GPIO8 |
| DBG ENA | GPIO9 |
| PB3 | GPIO10 |
| RST | GPIO11 |
| RX | GPIO12 |
| +3V3 | 3V3 |
| GND | GND |
| CLK | GPIO7 |
| DATA | GPIO6 |

GPIO8-GPIO12 were chosen for clean routing; the ESP32-S3 UART can be
remapped to these pins through the GPIO matrix. Change this table if firmware expects
different pins. The PTH test pads act as unshielded layer-change vias, so
routes can use either side: signal routes start on F.Cu from the pads and the
two power routes start on B.Cu from the pads.

## Fabrication notes

- 2-layer polyimide flex, 0.1 mm total thickness.
- ENIG finish for the 1 mm test pads and the castellation pads.
- Test pads and the two guide holes are plated through holes open on both
  sides; solder mask tenting is off for both the test pads and the two power
  vias. Power vias are 0.7 mm over a 0.3 mm drill (0.2 mm annular ring).
- Silkscreen text is at least 0.8 mm with 0.2 mm stroke and is kept clear of pads;
  ESP32 pin labels sit in the widened 22.6 mm tail margin.
- Left-side RST and RX run on B.Cu from their PTH test pads to target vias at
  (4.6, 42.8) and (4.6, 45.34) just inside ESP32 pins 11 and 12, with short
  F.Cu stubs into the castellation pads. TX, DBG ENA, PB3 and all right-side
  signals run on F.Cu.
- +3V3 runs on B.Cu from its PTH test pad to a target via at (4.6, 50.42)
  beside the ESP32 3V3 pin, then a short F.Cu stub. GND runs on B.Cu down the
  right side and across to a via at (4.6, 52.96) beside the GND pin, crossing
  under the DATA/CLK F.Cu routes on the way, then a short F.Cu stub.
- A stiffener behind the ESP32 footprint is recommended if the fab offers it.

## Checks

```sh
devbox run -- kicad-cli pcb drc Hardware/lightguide8-debug-flex/lightguide8-debug-flex.kicad_pcb
```
