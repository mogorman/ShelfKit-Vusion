# Vusion 2.6" label tray

Parametric OpenSCAD tray for the UU340 tag PCB. Two variants share the same
PCB nest:

| Variant | Use |
|---|---|
| `label` | Back tray with one CR2450 pocket. PCB snaps in on the two short ends; panel stays exposed. |
| `programmer` | Same tray, **no coin-cell hole**. The floor has a drop-in socket for the v5 pogo carrier (plates + strap), pins up. The bare PCB drops in component-side down and sits on the pins by gravity. |

## Files

| File | Purpose |
|---|---|
| `vusion-label-holder.scad` | Parametric model; `variant="label"` or `"programmer"`; `part="tray"`, `"assembly"`, `"template"` |
| `export-stl.sh` | Exports both print trays and both 1:1 templates |
| `stl/vusion-label-holder.stl` | Label tray |
| `stl/vusion-label-holder-template.svg` | Label 1:1 template |
| `stl/vusion-programmer-holder.stl` | Programmer tray |
| `stl/vusion-programmer-holder-template.svg` | Programmer 1:1 template |

## Board orientation

The design is in the **display view** (open front, panel side up):

- The board is component-side down, display side up.
- The FPC/connector is on the **right** end wall.
- The component-side left CR2450 is on the **right** of the display view.
- The top long edge (LED/screen side) is open; the clear bottom edge gets the
  support rail.

## Measured dimensions

| Item | Value |
|---|---|
| PCB | 76.1 × 36.6 × 0.88 mm |
| CR2450 (component-side left) | 25.2 mm from component-side left = 50.9 mm from display-view left, 18.3 mm up |
| Cell | CR2450, 24.5 mm × 5.0 mm |
| Cell lift off PCB | 1.1 mm |
| Cell hole (label variant) | 25.5 mm |
| Locator holes | PCB (35.9, 11.7) and (35.9, 15.2) |
| FPC opening | 18 mm on the right end wall, vertically centred |
| Snap sides | Left/right 36.6 mm ends only |
| Label tray | 78.9 × 37.0 × 10.5 mm |
| Programmer tray | 78.9 × 37.0 × 17.1 mm, 6 mm base |

## Programmer variant

The programmer variant holds the **v5 pogo carrier assembly** (plate1..4 +
strap_head + strap_nut, already bolted and wired):

1. Flip the carrier so the pogo tips and the two guide pegs point **up**.
2. Drop it into the socket rim on the tray floor. The strap faces fit inside
   the 31.74 × 14.75 mm rim; the pin tails/wires go into the 18 × 9 mm pocket
   under the carrier.
3. Lay the wire in the 8 mm cable groove to the front edge.
4. Drop the bare PCB in component-side down, FPC on the right. The carrier's
   guide pegs enter the 1.8 mm PCB holes and the pogo pins contact the pads.
   Gravity plus the slight end snap hold the board on the pins.
5. Remove the PCB by pressing the end tabs outward; lift the carrier out of
   the rim for handheld use.

Notes:

- Use a **bare PCB**. The v5 guide pegs protrude above the PCB and will hit the
  panel if it is fitted.
- Remove the coin cell before programming; the programmer variant has no
  coin-cell pocket.
- Nine P50 springs can lift a bare PCB. If contact is marginal, add a small
  weight on the PCB face or use lighter pins.

## Print

- Print with the back plate on the bed and open side up.
- PETG or PLA, 0.2 mm layers, 3 perimeters, 20–30% infill.
- No supports: lips, lead-ins and the socket rim are chamfered/vertical.
- The FPC notch, cell hole and programmer pocket/groove are open to the bed.

For the programmer tray, print the 1:1 template first and lay the PCB and the
v5 carrier on it. The carrier strap and its pegs should line up with the PCB
holes and pads.

## Fit checks

| Symptom | Change |
|---|---|
| PCB too tight in the tray | increase `pcb_clear` |
| PCB rattles | decrease `pcb_clear` |
| Snap too hard | decrease `lip` |
| Snap too loose | increase `lip` |
| Cell hole misaligned | adjust `cell_x` / `cell_y` |
| Carrier socket tight/loose | adjust `rim_clear` |
| Carrier pads misaligned | adjust `socket_x` / `socket_y` |
| Locator pegs bind (label) | set `pegs_on = false` |

## Export

```sh
./export-stl.sh
```
